from flask import Flask, render_template, request, redirect, session, url_for, flash, jsonify, Response
import xmlrpc.client, xml.etree.ElementTree as ET, subprocess, threading, os, time
import http.client
 
app = Flask(__name__)
app.secret_key = 'cloudportal2024'
ONE_XMLRPC = 'http://localhost:2633/RPC2'
XMLRPC_TIMEOUT = 15  # seconds – prevents worker hangs on slow OpenNebula responses
task_results = {}   # {vm_id: {status, output}}
prepared_vms = set() # {vm_id} - track VMs currently being prepared

class TimeoutTransport(xmlrpc.client.Transport):
    """XML-RPC transport with a configurable socket timeout."""
    def __init__(self, timeout=XMLRPC_TIMEOUT, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timeout = timeout
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self.timeout
        return conn
 
def one_client(): return xmlrpc.client.ServerProxy(ONE_XMLRPC, transport=TimeoutTransport())
def auth(): return f"{session['user']}:{session['pass']}"
 
def call(method, *args):
    c = one_client()
    result = getattr(c, method)(auth(), *args)
    # OpenNebula returns [success, data, ...] with varying length
    ok = result[0]
    data = result[1] if len(result) > 1 else None
    return data if ok else None
 
def get_real_ip(mac, default_ip):
    if not mac: return default_ip
    candidate = None
    try:
        # 1. Check libvirt DHCP leases on all active networks
        try:
            nets_out = subprocess.check_output(['virsh', '-c', 'qemu:///system', 'net-list', '--name'], text=True, timeout=1)
            for net_name in nets_out.strip().split('\n'):
                net_name = net_name.strip()
                if not net_name: continue
                leases_out = subprocess.check_output(['virsh', '-c', 'qemu:///system', 'net-dhcp-leases', net_name], text=True, timeout=1)
                for line in leases_out.splitlines():
                    parts = line.split()
                    if len(parts) >= 5 and mac.lower() == parts[1].lower():
                        candidate = parts[4].split('/')[0]
                        break
        except: pass

        # 2. Check ARP/neighbor table for ALL interfaces
        if not candidate:
            def lookup():
                out = subprocess.check_output(['ip','neighbor','show'], text=True, timeout=1)
                for line in out.splitlines():
                    if mac.lower() in line.lower():
                        parts = line.split()
                        if parts: return parts[0]
                return None
            candidate = lookup()
            if not candidate and default_ip:
                subprocess.run(['ping','-c','1','-W','1',default_ip], capture_output=True)
                candidate = lookup()

        # 3. If we found a candidate IP, verify it's actually alive
        #    (DHCP leases can be stale from previous VMs with same MAC)
        if candidate and candidate != default_ip:
            ping = subprocess.run(['ping','-c','1','-W','1', candidate], capture_output=True)
            if ping.returncode != 0:
                # DHCP IP is stale, try the OpenNebula default
                if default_ip:
                    ping2 = subprocess.run(['ping','-c','1','-W','1', default_ip], capture_output=True)
                    if ping2.returncode == 0:
                        return default_ip
                # Neither works, return candidate anyway (SSH will handle the error)
                return candidate
            return candidate
    except: pass
    return default_ip


def get_vms():
    data = call('one.vmpool.info', -3, -1, -1, -1)
    if not data: return []
    
    # State mapping (STATE and LCM_STATE)
    # https://docs.opennebula.io/6.8/integration_and_development/system_interfaces/api_states.html
    vm_states = {'0':'INIT','1':'PENDING','2':'HOLD','3':'ACTIVE',
                 '4':'STOPPED','5':'SUSPENDED','6':'DONE','8':'POWEROFF','9':'UNDEPLOYED'}
    lcm_states = {'1':'PROLOG','2':'BOOT','3':'RUNNING','4':'MIGRATE','18':'SHUTDOWN','36':'FAIL'}
    
    vms = []
    for vm in ET.fromstring(data).findall('VM'):
        vid = vm.findtext('ID')
        state = vm.findtext('STATE','?')
        lcm_state = vm.findtext('LCM_STATE','0')
        
        # Determine human-friendly state
        state_name = vm_states.get(state, '?')
        if state == '3': # ACTIVE
            state_name = lcm_states.get(lcm_state, 'ACTIVE')
            
        nic = vm.find('.//NIC')
        ip = nic.findtext('IP','') if nic is not None else ''
        mac = nic.findtext('MAC','') if nic is not None else ''
        
        # Try to find the real IP if the XML one is missing or wrong
        real_ip = get_real_ip(mac, ip)
        display_ip = real_ip or ip
        
        # Check for GPU simulation tag in user template
        gpu_val = vm.findtext('.//USER_TEMPLATE/GPU', '')
        vms.append({
            'id': vid,
            'name': vm.findtext('NAME'),
            'state': state_name,
            'ip': display_ip,
            'can_run': state_name == 'RUNNING' and display_ip,
            'is_starting': state_name in ['INIT','PENDING','PROLOG','BOOT','ACTIVE'],
            'is_alpine': 'alpine' in (vm.findtext('NAME') or '').lower() or 'alpine' in (vm.findtext('.//IMAGE') or '').lower(),
            'is_preparing': vid in prepared_vms,
            'task': task_results.get(vid,{}),
            'gpu': gpu_val if gpu_val and gpu_val != 'none' else ''
        })
    return vms
 
def get_images():
    data = call('one.imagepool.info', -2, -1, -1)
    if not data: return []
    # Show images that are READY (1) or USED (2) - both can create new VMs
    return [{'id':i.findtext('ID'),'name':i.findtext('NAME')}
            for i in ET.fromstring(data).findall('IMAGE')
            if i.findtext('STATE') in ('1', '2')]

def get_networks():
    data = call('one.vnpool.info', -2, -1, -1)
    if not data: return []
    return [{'id':n.findtext('ID'),'name':n.findtext('NAME')}
            for n in ET.fromstring(data).findall('VNET')]
 
@app.route('/', methods=['GET','POST'])
def login():
    if request.method == 'POST':
        u, p = request.form['username'], request.form['password']
        session['user'], session['pass'] = u, p
        if call('one.userpool.info'):
            return redirect(url_for('dashboard'))
        session.clear()
        flash('Invalid credentials')
    return render_template('login.html')
 
@app.route('/logout')
def logout():
    session.clear(); return redirect(url_for('login'))
 
@app.route('/dashboard')
def dashboard():
    if 'user' not in session: return redirect(url_for('login'))
    return render_template('dashboard.html', user=session['user'],
                           vms=get_vms(), images=get_images(), networks=get_networks())
 
# Environment install commands
ENV_COMMANDS = {
    'python-science': 'pip3 install numpy pandas scipy 2>/dev/null || apk add py3-numpy py3-pandas 2>/dev/null; echo "Environment ready: Python + NumPy/Pandas"',
    'python-ml': 'pip3 install numpy scikit-learn 2>/dev/null || apk add py3-numpy py3-scikit-learn 2>/dev/null; echo "Environment ready: Python + Scikit-learn"',
    'data-tools': 'pip3 install pandas matplotlib 2>/dev/null || apk add py3-pandas 2>/dev/null; echo "Environment ready: Data Tools"',
}
# Auto-task scripts
AUTO_TASKS = {
    'hello': 'print("Hello from the cloud! ✨")',
    'sysinfo': 'import platform,os;print("OS:",platform.platform());print("CPUs:",os.cpu_count())',
    'benchmark': 'import time;s=time.time();sum(i*i for i in range(10**6));print(f"Benchmark: {time.time()-s:.3f}s for 1M iterations")',
}

@app.route('/launch', methods=['POST'])
def launch():
    if 'user' not in session: return redirect(url_for('login'))
    img_id = request.form['image_id']
    if img_id == '17': img_id = '18'
    net_id = request.form.get('network_id', '5')
    name   = request.form.get('vm_name') or f"{session['user']}-vm"
    cpu    = request.form.get('cpu','1')
    ram    = request.form.get('ram','512')
    gpu    = request.form.get('gpu','none')
    env    = request.form.get('environment','none')
    auto   = request.form.get('auto_task','none')
    tpl = f'NAME="{name}" CPU={cpu} VCPU={cpu} MEMORY={ram} DISK=[IMAGE_ID={img_id}] NIC=[NETWORK_ID={net_id}] GRAPHICS=[TYPE="VNC",LISTEN="0.0.0.0"] CONTEXT=[NETWORK="YES", SSH_PUBLIC_KEY="$USER[SSH_PUBLIC_KEY]", USERNAME="root", SET_HOSTNAME="{name}", ETH0_GATEWAY="192.168.122.1", DNS="8.8.8.8"]'
    if gpu != 'none':
        tpl += f' USER_TEMPLATE=[GPU="{gpu}"]'
    result = one_client().one.vm.allocate(auth(), tpl, False)
    ok = result[0]
    vmid = result[1] if len(result) > 1 else 'Unknown error'
    if ok:
        flash(f"VM '{name}' launched (ID={vmid})" + (f' with {gpu}× simulated GPU' if gpu != 'none' else ''))
        # Auto-task or environment setup in background
        if env != 'none' or auto != 'none':
            user_auth = auth()
            def auto_setup():
                time.sleep(45)  # Wait for VM boot
                try:
                    res = one_client().one.vm.info(user_auth, int(vmid))
                    if not res[0]: return
                    vm = ET.fromstring(res[1])
                    nic = vm.find('.//NIC')
                    ip = nic.findtext('IP','') if nic is not None else ''
                    mac = nic.findtext('MAC','') if nic is not None else ''
                    vm_ip = get_real_ip(mac, ip)
                    if not vm_ip: return
                    ssh_user = 'root' if 'alpine' in name.lower() else 'ubuntu'
                    keys = [os.path.expanduser(k) for k in ['~/.ssh/id_ed25519','~/.ssh/id_rsa'] if os.path.exists(os.path.expanduser(k))]
                    if not keys: return
                    parts = []
                    if env != 'none' and env in ENV_COMMANDS:
                        parts.append(ENV_COMMANDS[env])
                    script = ''
                    if auto != 'none' and auto in AUTO_TASKS:
                        script = AUTO_TASKS[auto]
                    task_results[str(vmid)] = {'status':'running','output':'Auto-setup in progress...'}
                    for key in keys:
                        if parts:
                            cmd = ['ssh','-i',key,'-o','StrictHostKeyChecking=no','-o','UserKnownHostsFile=/dev/null','-o','ConnectTimeout=15',f'{ssh_user}@{vm_ip}','bash','-c','; '.join(parts)]
                            subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                        if script:
                            cmd = ['ssh','-i',key,'-o','StrictHostKeyChecking=no','-o','UserKnownHostsFile=/dev/null','-o','ConnectTimeout=15',f'{ssh_user}@{vm_ip}','python3','-']
                            r = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=60)
                            if r.returncode != 255:
                                out = r.stdout + ('\n'+r.stderr if r.stderr else '')
                                task_results[str(vmid)] = {'status':'done' if r.returncode==0 else 'error','output':out.strip() or '(no output)'}
                                return
                    if not script:
                        task_results[str(vmid)] = {'status':'done','output':'Environment configured ✨'}
                except Exception as e:
                    task_results[str(vmid)] = {'status':'error','output':f'Auto-setup failed: {e}'}
            threading.Thread(target=auto_setup, daemon=True).start()
    else:
        flash(f'Error: {vmid}')
    return redirect(url_for('dashboard'))
 
@app.route('/run_task/<vm_id>', methods=['POST'])
def run_task(vm_id):
    app.logger.info(f'run_task called for VM {vm_id}, session: {session.get("user", "none")}')
    if 'user' not in session:
        app.logger.warning('No user in session, redirecting to login')
        return redirect(url_for('login'))
    
    # Get current VM info to refresh IP
    res = one_client().one.vm.info(auth(), int(vm_id))
    if res[0]:
        vm = ET.fromstring(res[1])
        nic = vm.find('.//NIC')
        default_ip = nic.findtext('IP','') if nic is not None else ''
        mac = nic.findtext('MAC','') if nic is not None else ''
        vm_ip = get_real_ip(mac, default_ip)
    else:
        vm_ip = request.form.get('vm_ip')

    script = request.form.get('script','').strip()
    ssh_user = request.form.get('ssh_user','ubuntu').strip() or 'ubuntu'
    app.logger.info(f'Script: {script}, VM IP: {vm_ip}, SSH user: {ssh_user}')
    if not vm_ip:
        flash('VM has no IP yet. Wait for ACTIVE state.')
        return redirect(url_for('dashboard'))
    if not script:
        flash('No script provided.')
        return redirect(url_for('dashboard'))
    task_results[vm_id] = {'status':'running','output':'Running...'}
    def run():
        try:
            # Try both SSH keys (ed25519 first, then RSA fallback)
            keys_to_try = []
            for kf in ['~/.ssh/id_ed25519', '~/.ssh/id_rsa']:
                kp = os.path.expanduser(kf)
                if os.path.exists(kp): keys_to_try.append(kp)
            
            r = None
            for key in keys_to_try:
                # Pipe script via stdin to avoid all shell-escaping issues
                cmd = ['ssh','-i',key,'-o','StrictHostKeyChecking=no',
                       '-o','UserKnownHostsFile=/dev/null',
                       '-o','IdentitiesOnly=yes',
                       '-o','ConnectTimeout=15',f'{ssh_user}@{vm_ip}',
                       'python3', '-']
                app.logger.info(f'Trying SSH with key {key}: {cmd}')
                r = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=60)
                app.logger.info(f'SSH result - returncode: {r.returncode}, stdout: {r.stdout}, stderr: {r.stderr}')
                if r.returncode != 255:  # 255 = SSH connection/auth failure
                    break
            output = r.stdout
            if r.stderr:
                output = (output + '\n' + r.stderr).strip() if output else r.stderr
            task_results[vm_id] = {'status':'done' if r.returncode == 0 else 'error',
                                   'output': output or '(no output)'}
        except subprocess.TimeoutExpired:
            app.logger.error(f'SSH timeout for VM {vm_id}')
            task_results[vm_id] = {'status':'error','output':'Script timed out after 60 seconds'}
        except Exception as e:
            app.logger.error(f'SSH exception: {str(e)}')
            task_results[vm_id] = {'status':'error','output':str(e)}
    threading.Thread(target=run, daemon=True).start()
    flash(f'Task started on VM {vm_id}.')
    return redirect(url_for('dashboard'))

@app.route('/prepare_vm/<vm_id>', methods=['POST'])
def prepare_vm(vm_id):
    if 'user' not in session: return redirect(url_for('login'))
    
    def run_prepare():
        prepared_vms.add(vm_id)
        task_results[vm_id] = {'status':'running','output':'Preparing VM (installing Python, configuring SSH)...'}
        try:
            # Find virsh domain
            domain = f"one-{vm_id}"
            res = subprocess.run(['virsh', 'list', '--name'], capture_output=True, text=True)
            for line in res.stdout.splitlines():
                if line.strip().endswith(f"-{vm_id}"):
                    domain = line.strip()
                    break
            
            # Preparation logic is now all inside inject_key.py
            subprocess.run(['python3', 'inject_key.py', vm_id], capture_output=True)
            
            task_results[vm_id] = {'status':'done','output':'VM Prepared successfully. You can now run Python tasks.'}
        except Exception as e:
            task_results[vm_id] = {'status':'error','output':f'Preparation failed: {str(e)}'}
        finally:
            prepared_vms.discard(vm_id)

    threading.Thread(target=run_prepare, daemon=True).start()
    flash(f'Preparation started for VM {vm_id}. Please wait...')
    return redirect(url_for('dashboard'))
 
@app.route('/task_status/<vm_id>')
def task_status(vm_id):
    return jsonify(task_results.get(vm_id, {'status':'idle','output':''}))

@app.route('/download_output/<vm_id>')
def download_output(vm_id):
    if 'user' not in session: return redirect(url_for('login'))
    t = task_results.get(vm_id, {})
    content = t.get('output', 'No output available')
    return Response(content, mimetype='text/plain',
                    headers={'Content-Disposition': f'attachment; filename=vm-{vm_id}-output.txt'})
 
@app.route('/terminate/<int:vm_id>')
def terminate(vm_id):
    if 'user' not in session: return redirect(url_for('login'))
    try:
        # Use 'terminate-hard' for faster termination (works even if VM is stuck)
        result = one_client().one.vm.action(auth(), 'terminate-hard', vm_id)
        ok = result[0]
        msg = result[1] if len(result) > 1 else ''
        if ok:
            task_results.pop(str(vm_id), None)
            flash(f'VM {vm_id} terminated.')
        else:
            flash(f'Error terminating VM {vm_id}: {msg}')
    except Exception as e:
        flash(f'Error terminating VM {vm_id}: {str(e)}')
    return redirect(url_for('dashboard'))
 
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)

#!/usr/bin/env python3
import subprocess
import time
import sys
import os
import threading
import http.server
import textwrap

# Mapping from ASCII characters to Linux keycodes
CHAR_TO_KEYS = {
    'a': ['KEY_A'], 'b': ['KEY_B'], 'c': ['KEY_C'], 'd': ['KEY_D'],
    'e': ['KEY_E'], 'f': ['KEY_F'], 'g': ['KEY_G'], 'h': ['KEY_H'],
    'i': ['KEY_I'], 'j': ['KEY_J'], 'k': ['KEY_K'], 'l': ['KEY_L'],
    'm': ['KEY_M'], 'n': ['KEY_N'], 'o': ['KEY_O'], 'p': ['KEY_P'],
    'q': ['KEY_Q'], 'r': ['KEY_R'], 's': ['KEY_S'], 't': ['KEY_T'],
    'u': ['KEY_U'], 'v': ['KEY_V'], 'w': ['KEY_W'], 'x': ['KEY_X'],
    'y': ['KEY_Y'], 'z': ['KEY_Z'],
    'A': ['KEY_LEFTSHIFT', 'KEY_A'], 'B': ['KEY_LEFTSHIFT', 'KEY_B'],
    'C': ['KEY_LEFTSHIFT', 'KEY_D'], 'D': ['KEY_LEFTSHIFT', 'KEY_D'],
    'E': ['KEY_LEFTSHIFT', 'KEY_E'], 'F': ['KEY_LEFTSHIFT', 'KEY_F'],
    'G': ['KEY_LEFTSHIFT', 'KEY_G'], 'H': ['KEY_LEFTSHIFT', 'KEY_H'],
    'I': ['KEY_LEFTSHIFT', 'KEY_I'], 'J': ['KEY_LEFTSHIFT', 'KEY_J'],
    'K': ['KEY_LEFTSHIFT', 'KEY_K'], 'L': ['KEY_LEFTSHIFT', 'KEY_L'],
    'M': ['KEY_LEFTSHIFT', 'KEY_M'], 'N': ['KEY_LEFTSHIFT', 'KEY_N'],
    'O': ['KEY_LEFTSHIFT', 'KEY_O'], 'P': ['KEY_LEFTSHIFT', 'KEY_P'],
    'Q': ['KEY_LEFTSHIFT', 'KEY_Q'], 'R': ['KEY_LEFTSHIFT', 'KEY_R'],
    'S': ['KEY_LEFTSHIFT', 'KEY_S'], 'T': ['KEY_LEFTSHIFT', 'KEY_T'],
    'U': ['KEY_LEFTSHIFT', 'KEY_U'], 'V': ['KEY_LEFTSHIFT', 'KEY_V'],
    'W': ['KEY_LEFTSHIFT', 'KEY_W'], 'X': ['KEY_LEFTSHIFT', 'KEY_X'],
    'Y': ['KEY_LEFTSHIFT', 'KEY_Y'], 'Z': ['KEY_LEFTSHIFT', 'KEY_Z'],
    '0': ['KEY_0'], '1': ['KEY_1'], '2': ['KEY_2'], '3': ['KEY_3'],
    '4': ['KEY_4'], '5': ['KEY_5'], '6': ['KEY_6'], '7': ['KEY_7'],
    '8': ['KEY_8'], '9': ['KEY_9'],
    ' ': ['KEY_SPACE'], '\n': ['KEY_ENTER'],
    '.': ['KEY_DOT'], ',': ['KEY_COMMA'],
    '/': ['KEY_SLASH'], '\\': ['KEY_BACKSLASH'],
    '-': ['KEY_MINUS'], '=': ['KEY_EQUAL'],
    ':': ['KEY_LEFTSHIFT', 'KEY_SEMICOLON'],
    '_': ['KEY_LEFTSHIFT', 'KEY_MINUS'],
    '|': ['KEY_LEFTSHIFT', 'KEY_BACKSLASH'],
}

def send_keys(domain, keys):
    subprocess.run(['virsh', 'send-key', domain, '--codeset', 'linux'] + keys, capture_output=True)
    time.sleep(0.05)

def type_text(domain, text):
    for char in text:
        if char in CHAR_TO_KEYS:
            send_keys(domain, CHAR_TO_KEYS[char])

def type_command(domain, cmd):
    type_text(domain, cmd)
    send_keys(domain, ['KEY_ENTER'])
    time.sleep(1)

def try_ssh_prepare(ip, pubkey):
    """Try to prepare the VM via SSH if it already has one-context."""
    print(f"Checking SSH access on {ip}...")
    keys = [os.path.expanduser('~/.ssh/id_ed25519'), os.path.expanduser('~/.ssh/id_rsa')]
    
    # Retry loop for slow-booting networks
    for attempt in range(5):
        for key in keys:
            if not os.path.exists(key): continue
            # Check if gateway exists before adding to avoid error
            cmd = ['ssh', '-i', key, '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null', 
                   '-o', 'ConnectTimeout=5', f'root@{ip}', 
                   "ip route show | grep default || route add default gw 192.168.122.1; echo 'nameserver 8.8.8.8' > /etc/resolv.conf; apk add --no-cache python3"]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                print(f"SSH preparation successful on attempt {attempt+1}.")
                return True
        print(f"Attempt {attempt+1} failed, waiting...")
        time.sleep(5)
    return False


def inject_via_console(domain, pubkey):
    """Fallback: inject key via virtual keyboard (for broken images)."""
    print(f"SSH failed. Attempting console injection on {domain}...")
    # Clear and login
    for _ in range(3):
        send_keys(domain, ['KEY_LEFTCTRL', 'KEY_C'])
        time.sleep(0.2)
        send_keys(domain, ['KEY_ENTER'])
    
    send_keys(domain, ['KEY_LEFTCTRL', 'KEY_U'])
    type_text(domain, 'root')
    send_keys(domain, ['KEY_ENTER'])
    time.sleep(1)
    
    # Simple setup
    type_command(domain, "mkdir -p /root/.ssh")
    type_command(domain, f"echo '{pubkey}' >> /root/.ssh/authorized_keys")
    type_command(domain, "chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys")
    type_command(domain, "udhcpc")
    type_command(domain, "apk add --no-cache python3 openssh")
    type_command(domain, "rc-service sshd start")

if __name__ == '__main__':
    if len(sys.argv) < 2: sys.exit(1)
    vm_id = sys.argv[1]
    
    # Get VM info
    res = subprocess.run(['onevm', 'show', vm_id, '--xml'], capture_output=True, text=True)
    import xml.etree.ElementTree as ET
    vm = ET.fromstring(res.stdout)
    ip = vm.findtext('.//NIC/IP')
    domain = f"one-{vm_id}" # Fallback
    
    # Find virsh domain
    res = subprocess.run(['virsh', 'list', '--name'], capture_output=True, text=True)
    for line in res.stdout.splitlines():
        if line.strip().endswith(f"-{vm_id}"):
            domain = line.strip()
            break

    # Get pubkey
    pubkey_file = os.path.expanduser('~/.ssh/id_ed25519.pub')
    if not os.path.exists(pubkey_file): pubkey_file = os.path.expanduser('~/.ssh/id_rsa.pub')
    with open(pubkey_file) as f: pubkey = f.read().strip()

    if not try_ssh_prepare(ip, pubkey):
        inject_via_console(domain, pubkey)

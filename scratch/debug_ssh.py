import requests
import json

try:
    # Try to reach the portal dashboard to see flashed messages if possible
    # or just check the task results if we had an API for it.
    # Since we don't, we'll check the logs if they exist.
    pass
except:
    pass

# Let's just try to SSH to .105 ourselves with more verbose output
import subprocess
print("Testing SSH to 192.168.122.105...")
res = subprocess.run(['ssh', '-v', '-i', '/home/osboxes/.ssh/id_ed25519', 
                      '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=5', 
                      'ubuntu@192.168.122.105', 'echo hello'], 
                     capture_output=True, text=True)
print(f"Return code: {res.returncode}")
print("Stderr snippet:")
print("\n".join(res.stderr.splitlines()[-10:]))

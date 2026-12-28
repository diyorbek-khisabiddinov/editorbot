import os
p = r"C:\Windows\System32\drivers\etc\hosts" if os.name == "nt" else "/etc/hosts"
line = "\n127.0.0.1 fake-editor-diag.trycloudflare.com\n"
if os.name == "nt": open(p, "a").write(line)
else: os.system(f"echo '{line.strip()}' | sudo tee -a {p}")

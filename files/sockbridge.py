#!/usr/bin/env python3
"""Forward a Unix domain socket to a TCP port (xTool algo-server running under Wine).
Usage: sockbridge.py UNIX_SOCKET_PATH HOST PORT"""
import os, socket, sys, threading

path, host, port = sys.argv[1], sys.argv[2], int(sys.argv[3])

def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try: s.shutdown(socket.SHUT_RDWR)
            except OSError: pass

def handle(c):
    try:
        t = socket.create_connection((host, port), timeout=5)
        t.settimeout(None)
    except OSError:
        c.close()
        return
    threading.Thread(target=pipe, args=(c, t), daemon=True).start()
    pipe(t, c)
    c.close(); t.close()

try: os.unlink(path)
except FileNotFoundError: pass
srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(path)
os.chmod(path, 0o600)
srv.listen(64)
try:
    while True:
        c, _ = srv.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()
finally:
    try: os.unlink(path)
    except OSError: pass

#!/usr/bin/env python3
"""Patch the extracted xTool Studio app for stock (unpatched) Linux Electron.
The Windows build ships a custom Electron that can load an ES-module preload in
sandboxed renderers; stock Electron cannot, so convert rpc-preload.mjs to CommonJS.
Usage: patch_app.py APP_DIR   (APP_DIR = resources/app)"""
import glob, os, sys

build = os.path.join(sys.argv[1], '.vite', 'build')
src = os.path.join(build, 'rpc-preload.mjs')
s = open(src, encoding='utf-8').read()

lines = s.split('\n')
imports = []
while lines and lines[0].startswith('import '):
    imports.append(lines.pop(0))
known = {
    'import "node:module";',
    'import { contextBridge, ipcRenderer } from "electron";',
    'import process from "node:process";',
    'import { contextBridge as contextBridge$1, ipcRenderer as ipcRenderer$1, webUtils } from "electron/renderer";',
    'import { webcrypto } from "node:crypto";',
}
unknown = [i for i in imports if i not in known]
if unknown:
    sys.exit('rpc-preload.mjs has unexpected imports (newer xTool version?): %r' % unknown)

body = '\n'.join(lines)
body = body.replace('export { getWebContentsIdByRendererName }',
                    'module.exports = { getWebContentsIdByRendererName }')
if '\nexport ' in body or body.startswith('export '):
    sys.exit('rpc-preload.mjs has unexpected exports')
out = '''"use strict";
const { contextBridge, ipcRenderer, webUtils } = require("electron");
const contextBridge$1 = contextBridge, ipcRenderer$1 = ipcRenderer;
const webcrypto = globalThis.crypto;
''' + body
open(os.path.join(build, 'rpc-preload.cjs'), 'w', encoding='utf-8').write(out)

n = 0
for f in glob.glob(os.path.join(build, '*.js')):
    t = open(f, encoding='utf-8').read()
    if '/rpc-preload.mjs`' in t:
        n += t.count('/rpc-preload.mjs`')
        open(f, 'w', encoding='utf-8').write(t.replace('/rpc-preload.mjs`', '/rpc-preload.cjs`'))
if n == 0:
    sys.exit('no reference to rpc-preload.mjs found')
print('patched %d preload reference(s)' % n)

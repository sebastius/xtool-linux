'use strict'
// Pure-JS Linux replacement for @atomm-studio/system-rs (native module only shipped for Windows).
const fs = require('fs')
const os = require('os')

const CLK_TCK = 100
const PAGE = 4096
const cpuPrev = new Map()

function readProc(pid) {
  try {
    const stat = fs.readFileSync(`/proc/${pid}/stat`, 'utf8')
    const r = stat.lastIndexOf(')')
    const name = stat.slice(stat.indexOf('(') + 1, r)
    const f = stat.slice(r + 2).split(' ')
    const ppid = Number(f[1])
    const ticks = Number(f[11]) + Number(f[12])
    const rss = Number(f[21]) * PAGE
    let cmd = []
    try { cmd = fs.readFileSync(`/proc/${pid}/cmdline`, 'utf8').split('\0').filter(Boolean) } catch {}
    return { pid, ppid, name, ticks, rss, cmd }
  } catch { return null }
}

function getAppProcesses(rootPid) {
  const all = []
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d)) continue
    const p = readProc(Number(d))
    if (p) all.push(p)
  }
  const children = new Map()
  for (const p of all) {
    if (!children.has(p.ppid)) children.set(p.ppid, [])
    children.get(p.ppid).push(p)
  }
  const byPid = new Map(all.map(p => [p.pid, p]))
  const out = []
  const now = Date.now()
  const stack = byPid.has(rootPid) ? [byPid.get(rootPid)] : []
  while (stack.length) {
    const p = stack.pop()
    const prev = cpuPrev.get(p.pid)
    let cpu = 0
    if (prev && now > prev.t) cpu = ((p.ticks - prev.ticks) / CLK_TCK) / ((now - prev.t) / 1000) * 100
    cpuPrev.set(p.pid, { ticks: p.ticks, t: now })
    out.push({ pid: p.pid, ppid: p.ppid, name: p.name, memory: p.rss, rss: p.rss, cpu: Math.max(0, cpu), cmd: p.cmd })
    for (const c of children.get(p.pid) || []) stack.push(c)
  }
  return out
}

function getMemoryInfo() {
  const total = os.totalmem(), free = os.freemem()
  let available = free
  try {
    const m = /MemAvailable:\s+(\d+)/.exec(fs.readFileSync('/proc/meminfo', 'utf8'))
    if (m) available = Number(m[1]) * 1024
  } catch {}
  return { total, available, used: total - available, free }
}

function getOsInfo() {
  let name = 'Linux', ver = ''
  try {
    const t = fs.readFileSync('/etc/os-release', 'utf8')
    name = (/^NAME="?([^"\n]*)/m.exec(t) || [])[1] || name
    ver = (/^VERSION_ID="?([^"\n]*)/m.exec(t) || [])[1] || ''
  } catch {}
  return { name, osVersion: ver, longOsVersion: `Linux ${ver} ${name}`.trim(), kernelVersion: os.release(), hostname: os.hostname() }
}

module.exports = { getAppProcesses, getMemoryInfo, getOsInfo }

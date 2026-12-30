#!/usr/bin/env python3
import contextlib
import fcntl
import hashlib
import hmac
import html
import ipaddress
import http.cookies
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from python_multipart import parse_form
from python_multipart.exceptions import FormParserError, MultipartParseError


BASE_DIR = os.environ.get("R2_DRIVE_DATA", "/opt/r2-drive/data")
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "drive.sqlite3")
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
APP_VERSION = "v2.0.0"
SITE_NAME = os.environ.get("R2_DRIVE_SITE_NAME", "dx-wp")
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#2563eb"/>'
    '<path d="M7 11.5a2 2 0 0 1 2-2h4.2l1.8 2H23a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-10z" fill="none" stroke="#fff" stroke-width="2.1" stroke-linejoin="round"/>'
    '<path d="M12 17.5h8" stroke="#fff" stroke-width="2.1" stroke-linecap="round"/>'
    '</svg>'
)
FAVICON_DATA_URI = "data:image/svg+xml," + urllib.parse.quote(FAVICON_SVG, safe="")
COOKIE_NAME = "r2_drive_session"
CSRF_COOKIE_NAME = "dx_csrf"
SESSION_SECONDS = 30 * 86400


class LoginRateLimiter:
    MAX_KEYS = 4096

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets = {}

    def _cfg(self):
        def env_int(name, default, minimum=1):
            try:
                return max(minimum, int(os.environ.get(name, str(default))))
            except ValueError:
                return default
        window = env_int("R2_DRIVE_LOGIN_WINDOW_SEC", 300, 1)
        max_user = env_int("R2_DRIVE_LOGIN_MAX_ATTEMPTS", 5, 1)
        max_ip = env_int("R2_DRIVE_LOGIN_IP_MAX_ATTEMPTS", 15, max_user)
        cooldown = env_int("R2_DRIVE_LOGIN_COOLDOWN_SEC", 60, 1)
        max_cooldown = env_int("R2_DRIVE_LOGIN_MAX_COOLDOWN_SEC", 300, cooldown)
        return window, max_user, max_ip, cooldown, max_cooldown

    def _prune(self, current, window):
        if len(self._buckets) < 512:
            return
        stale = [k for k, v in self._buckets.items() if v["blocked_until"] <= current and not [t for t in v["fails"] if current - t < window]]
        for k in stale:
            del self._buckets[k]
        if len(self._buckets) >= self.MAX_KEYS:
            oldest = sorted(self._buckets.items(), key=lambda kv: kv[1]["last_seen"])[: len(self._buckets) - self.MAX_KEYS + 256]
            for k, _ in oldest:
                del self._buckets[k]

    def check(self, ip, username):
        current = time.time()
        window, _, _, _, _ = self._cfg()
        keys = [(ip, (username or "").strip().lower()), (ip, "*")]
        with self._lock:
            self._prune(current, window)
            retry = 0
            for key in keys:
                entry = self._buckets.get(key)
                if entry and entry["blocked_until"] > current:
                    retry = max(retry, int(entry["blocked_until"] - current) + 1)
            return retry

    def record_failure(self, ip, username):
        current = time.time()
        window, max_user, max_ip, cooldown, max_cooldown = self._cfg()
        targets = [((ip, (username or "").strip().lower()), max_user), ((ip, "*"), max_ip)]
        with self._lock:
            self._prune(current, window)
            for key, limit in targets:
                entry = self._buckets.get(key) or {"fails": [], "blocked_until": 0.0, "strikes": 0, "last_seen": current}
                entry["fails"] = [t for t in entry["fails"] if current - t < window]
                entry["fails"].append(current)
                entry["last_seen"] = current
                if len(entry["fails"]) >= limit:
                    entry["strikes"] = min(entry["strikes"] + 1, 4)
                    duration = min(max_cooldown, cooldown * (2 ** (entry["strikes"] - 1)))
                    entry["blocked_until"] = max(entry["blocked_until"], current + duration)
                    entry["fails"] = []
                self._buckets[key] = entry

    def record_success(self, ip, username):
        key = (ip, (username or "").strip().lower())
        with self._lock:
            self._buckets.pop(key, None)


LOGIN_LIMITER = LoginRateLimiter()
MAX_NAME = 180
MAX_UPLOAD_BYTES = int(os.environ.get("R2_DRIVE_MAX_UPLOAD_BYTES", str(10 * 1024**3)))
MAX_JSON_BYTES = 1024 * 1024
DOWNLOAD_CHUNK_SIZE = 16 * 1024
IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>dx-wp</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <style>
    :root{--accent:#2563eb;--success:#059669;--danger:#dc2626;--bg:#f7f7f5;--surface:#fff;--soft:#f4f4f5;--text:#18181b;--muted:#71717a;--faint:#a1a1aa;--border:#e4e4e7;font-family:Inter,"Noto Sans SC",system-ui,sans-serif;color:var(--text);background:var(--bg)}*{box-sizing:border-box}body{margin:0;background:var(--bg)}button,input{font:inherit}button{cursor:pointer}.splash,.auth{min-height:100vh;display:grid;place-items:center;padding:20px}.card{width:min(420px,100%);padding:28px;border:1px solid var(--border);border-radius:10px;background:#fff;box-shadow:0 18px 48px #18181b14}.brand{display:flex;align-items:center;gap:12px;margin-bottom:26px}.mark{width:42px;height:42px;border-radius:8px;background:var(--accent);color:#fff;display:grid;place-items:center;font-weight:900}.brand span{display:grid;gap:2px}.brand small,.muted{color:var(--muted)}h1{margin:0 0 8px;font-size:27px}.card p{margin:0 0 22px;color:var(--muted);line-height:1.65}label{display:grid;gap:8px;margin:15px 0;font-size:13px;font-weight:750}input{height:44px;border:1px solid var(--border);border-radius:8px;padding:0 12px;outline:none}input:focus{border-color:#93b4f5;box-shadow:0 0 0 3px #2563eb1a}.primary,.secondary,.icon{height:40px;border-radius:8px;border:0;display:inline-flex;align-items:center;justify-content:center;gap:7px;font-weight:780}.primary{background:var(--accent);color:#fff;padding:0 14px}.secondary{background:#fff;border:1px solid var(--border);color:var(--text);padding:0 14px}.icon{width:38px;background:#fff;border:1px solid var(--border);color:var(--muted)}.full{width:100%;height:48px;margin-top:12px}.alert{display:flex;align-items:center;gap:8px;min-height:40px;border:1px solid #fee2e2;background:#fef2f2;color:var(--danger);border-radius:8px;padding:9px 12px;margin-bottom:14px;font-size:13px;font-weight:700}.shell{height:100vh;display:grid;grid-template-columns:220px minmax(0,1fr);overflow:hidden}aside{background:#fff;border-right:1px solid var(--border);padding:22px 14px 16px;display:flex;flex-direction:column}.nav{height:42px;border:0;border-radius:8px;background:#eff6ff;color:var(--accent);display:flex;align-items:center;gap:10px;padding:0 12px;font-weight:760}.logout{margin-top:auto;background:transparent;color:var(--muted);justify-content:flex-start}.work{min-width:0;overflow:auto;padding:26px 30px 52px}.work header{display:flex;align-items:center;justify-content:space-between;gap:18px;margin-bottom:22px}.work h1{margin:4px 0 0}.toolbar{display:flex;align-items:center;gap:10px;margin-bottom:16px}.crumbs{min-width:0;margin-right:auto;display:flex;gap:7px;align-items:center;overflow:auto;color:var(--faint)}.crumbs button{border:0;background:transparent;color:var(--muted);font-weight:760;padding:7px 3px;white-space:nowrap}.crumbs button:last-child{color:var(--text)}.search{width:220px;height:40px}.picker{position:relative;overflow:hidden}.picker input{position:absolute;inset:0;opacity:0}.drop{min-height:88px;border:1.5px dashed #b6c8f6;background:#ffffffb8;border-radius:8px;display:flex;align-items:center;gap:14px;padding:18px;color:var(--muted);margin-bottom:18px}.drop.drag{border-color:var(--accent);background:#eff6ff}.uploads{display:grid;gap:9px;margin-bottom:16px}.task{background:#fff;border:1px solid var(--border);border-radius:8px;padding:12px}.task div:first-child{display:flex;justify-content:space-between;gap:14px;font-size:12px}.bar{height:7px;background:#e5e7eb;border-radius:99px;overflow:hidden;margin-top:10px}.bar i{display:block;height:100%;background:var(--accent)}.list-scroll{overflow-x:auto}.list{min-width:1140px;background:#fff;border:1px solid var(--border);border-radius:8px;overflow:hidden}.head,.row{display:grid;grid-template-columns:minmax(220px,1.8fr) 74px 92px 92px 92px 82px 150px 250px;align-items:center;gap:9px;padding:0 16px}.head{height:42px;background:var(--soft);color:var(--muted);font-size:11px;font-weight:800}.row{min-height:62px;border-top:1px solid var(--border);font-size:12px;color:var(--muted)}.name{min-width:0;border:0;background:transparent;color:var(--text);display:flex;align-items:center;gap:12px;text-align:left;padding:8px 0}.ico{width:36px;height:36px;border-radius:8px;background:#eef2ff;color:var(--accent);display:grid;place-items:center;flex:none}.name span:last-child{min-width:0;display:grid;gap:3px}.name b{font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.name small{color:var(--faint);font-size:10px}.privacy{width:72px;height:28px;border-radius:99px;border:0;font-size:11px;font-weight:800}.privacy.private{background:#f4f4f5;color:#52525b}.privacy.public{background:#ecfdf5;color:var(--success)}.limit-btn{height:28px;border:1px solid var(--border);border-radius:7px;background:#fff;color:var(--muted);font-size:11px;font-weight:800;padding:0 8px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.limit-btn:hover{border-color:#93b4f5;color:var(--accent);background:#eff6ff}.modal-backdrop{position:fixed;inset:0;background:#18181b66;display:grid;place-items:center;padding:20px;z-index:20}.modal{width:min(440px,100%);background:#fff;border:1px solid var(--border);border-radius:10px;box-shadow:0 20px 60px #18181b33;padding:24px}.modal h2{margin:0 0 8px;font-size:20px}.modal p{margin:0 0 18px;color:var(--muted);word-break:break-word}.limit-field{display:grid;grid-template-columns:minmax(0,1fr) 54px;align-items:center;border:1px solid var(--border);border-radius:8px;overflow:hidden}.limit-field input{border:0;border-radius:0}.limit-field span{height:44px;display:grid;place-items:center;background:var(--soft);color:var(--muted);font-size:12px;font-weight:800}.modal-actions{display:flex;justify-content:flex-end;gap:10px;margin-top:20px}.actions{display:flex;justify-content:flex-end;gap:4px}.actions button{width:30px;height:30px;border:0;border-radius:7px;background:transparent;color:var(--muted)}.actions button:hover{background:#eff6ff;color:var(--accent)}.actions button:last-child:hover{background:#fef2f2;color:var(--danger)}.empty{min-height:220px;display:grid;place-items:center;color:var(--muted);font-size:13px;font-weight:700;border-top:1px solid var(--border)}.toast{position:fixed;right:24px;bottom:24px;min-height:42px;display:flex;align-items:center;background:#18181b;color:#fff;border-radius:8px;padding:0 16px;font-size:12px;font-weight:780}@media(max-width:920px){.shell{display:block;height:auto}.shell aside{display:none}.work{height:auto;min-height:100vh;padding:20px 16px 40px}.toolbar{align-items:stretch;flex-wrap:wrap}.crumbs{width:100%}.search{flex:1;min-width:160px}.head{display:none}.list-scroll{overflow:visible}.list{min-width:0;background:transparent;border:0;display:grid;gap:9px;overflow:visible}.row{grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"name actions" "meta privacy";min-height:74px;background:#fff;border:1px solid var(--border);border-radius:8px;padding:10px 12px}.row .name{grid-area:name}.row .size-cell{grid-area:meta;padding-left:48px}.row .count-cell,.row .traffic-cell,.row .limit-cell,.row .updated-cell{display:none}.row .privacy-cell{grid-area:privacy}.actions{grid-area:actions;gap:3px}.actions button{display:none}.actions button:first-child,.actions button:last-child,.actions.file-actions button:nth-child(2),.actions.file-actions button:nth-child(3){display:block}.actions.file-actions button{width:28px}.modal{padding:22px}}@media(max-width:560px){.card{padding:22px}.work h1{font-size:23px}.secondary,.picker{flex:1}.modal-actions .secondary,.modal-actions .primary{flex:1}}
  </style>
  <style>
    .nav-group{display:grid;gap:6px}.nav.active{background:#eff6ff;color:var(--accent)}.nav:not(.active){background:transparent;color:var(--muted)}.mobile-nav{display:none}.image-drop{min-height:118px;border:1.5px dashed #9db6ef;background:#eff6ffb8;border-radius:10px;display:grid;place-items:center;gap:5px;padding:18px;margin-bottom:16px;color:var(--muted);text-align:center;transition:background .15s,border-color .15s}.image-drop.drag{border-color:var(--accent);background:#dbeafe;color:var(--text)}.image-drop b{color:var(--text);font-size:14px}.image-drop small{font-size:12px}.image-drop input{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}.image-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:14px}.image-toolbar .crumbs{margin-right:auto;width:auto}.image-toolbar .secondary,.image-toolbar .primary,.image-toolbar .icon{height:36px}.view-toggle{display:flex;gap:3px;padding:3px;background:var(--soft);border-radius:8px}.view-toggle button{height:30px;padding:0 10px;border:0;border-radius:6px;background:transparent;color:var(--muted);font-size:12px;font-weight:800}.view-toggle button.active{background:#fff;color:var(--accent);box-shadow:0 1px 3px #18181b1a}.image-selection-bar{display:flex;align-items:center;gap:8px;min-height:40px;padding:8px 10px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;margin-bottom:14px;font-size:12px;font-weight:800}.image-selection-bar .spacer{margin-right:auto}.image-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.image-card{position:relative;min-width:0;background:#fff;border:1px solid var(--border);border-radius:8px;overflow:hidden}.image-card.selected{border-color:#2563eb;box-shadow:0 0 0 2px #2563eb33}.image-thumb{display:block;width:100%;aspect-ratio:4/3;border:0;background:#f4f4f5;padding:0;overflow:hidden}.image-thumb img{width:100%;height:100%;object-fit:cover;display:block}.image-info{display:grid;gap:5px;padding:12px 13px 5px}.image-info b{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.image-info small{color:var(--muted);font-size:11px}.image-actions{display:flex;flex-wrap:wrap;gap:6px;padding:8px 13px 13px}.image-actions .secondary{height:31px;padding:0 8px;font-size:11px}.image-select{position:absolute;left:10px;top:10px;z-index:2;width:26px;height:26px;border:2px solid #fff;border-radius:7px;background:#ffffffd9;box-shadow:0 1px 4px #18181b33;color:transparent;display:grid;place-items:center;font-size:15px;font-weight:900;padding:0}.image-select.selected{background:var(--accent);color:#fff;border-color:var(--accent)}.image-folder-card{min-height:180px;display:grid;align-content:center;justify-items:center;gap:8px;padding:20px;background:#fff;border:1px solid var(--border);border-radius:8px;color:var(--text)}.image-folder-card b{font-size:14px}.image-folder-card small{color:var(--muted)}.image-list .image-folder-card{min-height:64px;display:grid;grid-template-columns:42px minmax(0,1fr) auto;grid-template-areas:"icon name actions";align-content:center;justify-items:start;padding:8px 12px;text-align:left}.image-list .image-folder-card>div:first-child{grid-area:icon}.image-list .image-folder-card>b{grid-area:name}.image-list .image-folder-card>small{grid-area:name;align-self:end;margin-left:0;padding-top:22px}.image-list .image-folder-card>.image-actions{grid-area:actions;padding:0;justify-content:flex-end}.image-list{display:grid;gap:8px}.image-list-row{display:grid;grid-template-columns:32px 52px minmax(0,1fr) 100px 160px minmax(260px,auto);gap:10px;align-items:center;min-height:64px;padding:8px 12px;background:#fff;border:1px solid var(--border);border-radius:8px;font-size:12px}.image-list-row.selected{border-color:#2563eb;box-shadow:0 0 0 2px #2563eb33}.image-list-row img{width:48px;height:48px;object-fit:cover;border-radius:6px;background:var(--soft)}.image-list-row .image-list-name{min-width:0;display:grid;gap:3px}.image-list-name b{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.image-list-name small{color:var(--muted)}.image-list-actions{display:flex;justify-content:flex-end;gap:4px;flex-wrap:wrap}.image-list-actions button{height:30px;padding:0 7px;font-size:11px}.image-empty{grid-column:1/-1;border:1px solid var(--border);border-radius:8px}.image-preview-modal{position:relative;width:min(960px,100%);max-height:calc(100vh - 40px);display:grid;place-items:center;gap:10px}.image-preview-modal img{max-width:100%;max-height:calc(100vh - 100px);object-fit:contain;border-radius:8px;box-shadow:0 20px 60px #0008}.image-preview-modal p{margin:0;color:#fff;font-size:13px;word-break:break-word;text-align:center}.image-close{position:absolute;right:-4px;top:-4px;z-index:1;background:#fff;color:var(--text);font-size:22px}.danger-primary{background:var(--danger)}.task-error{display:block;margin-top:7px;color:var(--danger);font-size:11px}@media(max-width:920px){.mobile-nav{display:block;min-width:0}.mobile-nav .nav-group{display:flex;gap:4px}.mobile-nav .nav{height:36px;padding:0 8px;font-size:12px}.image-drop{min-height:96px;padding:14px}.image-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.image-actions{gap:4px}.image-actions .secondary{flex:1;min-width:calc(50% - 4px)}.image-list .image-folder-card{min-height:68px}.image-list-row{grid-template-columns:32px 48px minmax(0,1fr) auto;grid-template-areas:"select thumb name actions" "select thumb meta actions";min-height:68px}.image-list-row .image-list-select{grid-area:select}.image-list-row img{grid-area:thumb}.image-list-row .image-list-name{grid-area:name}.image-list-row .image-list-meta{grid-area:meta}.image-list-row .image-list-actions{grid-area:actions;max-width:112px}.image-list-row .image-list-size,.image-list-row .image-list-date{display:none}.image-preview-modal{width:100%}}@media(max-width:560px){.image-grid{grid-template-columns:repeat(1,minmax(0,1fr));gap:9px}.image-actions .secondary{min-width:calc(50% - 4px)}.image-toolbar{align-items:stretch}.image-toolbar .crumbs{width:100%;margin-right:0}.image-toolbar .secondary,.image-toolbar .primary{flex:1}.view-toggle{width:100%}.view-toggle button{flex:1}.image-list-row .image-list-actions button{font-size:10px;padding:0 5px}}
  </style>
  <style>
    .danger-action{color:var(--danger)!important}
    /* Keep list rows bounded: only the file information column may shrink. */
    .image-list-row{grid-template-columns:32px 56px minmax(0,1fr) 84px 140px minmax(0,300px);min-width:0;overflow:hidden}
    .image-list-row .image-list-select{position:static;left:auto;top:auto;grid-column:1;width:26px;height:26px}
    .image-list-row>img{display:block;flex-shrink:0;cursor:pointer}
    .image-list-row .image-list-name{min-width:0;max-width:100%;overflow:hidden}
    .image-list-name b{display:block;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .image-list-actions{min-width:0;max-width:100%;overflow:hidden;flex-wrap:nowrap}
    .image-list-actions button{min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:0 1 auto}
    @media(max-width:920px){
      .image-list-row{grid-template-columns:32px 48px minmax(0,1fr);grid-template-areas:"select thumb name" "select thumb meta" "actions actions actions";min-width:0}
      .image-list-row .image-list-name{min-width:0;max-width:100%;overflow:hidden}
      .image-list-row .image-list-actions{width:100%;max-width:none;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;overflow:hidden}
      .image-list-row .image-list-actions button{width:100%;padding:0 3px}
    }
    .image-move-modal{display:flex;flex-direction:column;max-height:min(680px,calc(100vh - 40px));overflow:hidden}
    .image-move-crumbs{display:flex;align-items:center;gap:5px;min-width:0;overflow-x:auto;margin:4px 0 14px;color:var(--faint)}
    .image-move-crumbs button{border:0;background:transparent;color:var(--muted);font-weight:760;padding:6px 2px;white-space:nowrap}
    .image-move-crumbs button:last-of-type{color:var(--text)}
    .image-move-folders{display:grid;gap:7px;min-height:120px;max-height:360px;overflow:auto;padding:1px}
    .image-move-folder{width:100%;min-width:0;height:44px;border:1px solid var(--border);border-radius:8px;background:#fff;color:var(--text);display:flex;align-items:center;gap:9px;padding:0 11px;text-align:left}
    .image-move-folder span:last-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .image-move-empty{min-height:100px;display:grid;place-items:center;color:var(--muted);font-size:12px}
    .mobile-drawer-backdrop{display:none}
    .mobile-menu-button{display:none}
    .image-more-sheet{display:none}
    @media(max-width:560px){.image-selection-bar{flex-wrap:wrap}.image-selection-bar .spacer{display:none}.image-selection-bar .secondary,.image-selection-bar .primary{flex:1}.image-move-modal{max-height:calc(100vh - 24px);padding:20px}.image-move-folders{max-height:calc(100vh - 280px)}}
  </style>
  <style>
    @media(max-width:920px){
      body.drawer-open{overflow:hidden}
      .mobile-menu-button{display:inline-flex;width:40px;height:40px;flex:0 0 40px;font-size:20px}
      .mobile-header{display:flex!important;align-items:center;gap:10px;margin-bottom:10px!important;padding-top:env(safe-area-inset-top)}
      .mobile-header .mobile-title{min-width:0;flex:1}.mobile-header .mobile-title b{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:18px}.mobile-header .mobile-title small{display:block;color:var(--muted);font-size:11px;margin-top:3px}
      .mobile-header .icon{flex:0 0 38px}
      .mobile-drawer-backdrop{display:block;position:fixed;inset:0;background:#18181b66;z-index:40;opacity:0;pointer-events:none;transition:opacity .18s}
      .mobile-drawer-backdrop.open{opacity:1;pointer-events:auto}
      .mobile-drawer{position:fixed;z-index:41;inset:0 auto 0 0;width:min(290px,80vw);padding:calc(18px + env(safe-area-inset-top)) 14px calc(18px + env(safe-area-inset-bottom));background:#fff;transform:translateX(-105%);transition:transform .18s;box-shadow:18px 0 40px #18181b22;display:flex;flex-direction:column}
      .mobile-drawer.open{transform:translateX(0)}.mobile-drawer .brand{margin:0 8px 22px}.mobile-drawer .nav-group{display:grid;gap:6px}.mobile-drawer .nav{height:44px}.mobile-drawer .drawer-divider{height:1px;background:var(--border);margin:16px 0}.mobile-drawer .drawer-refresh{justify-content:flex-start;background:transparent;color:var(--muted)}.mobile-drawer .drawer-logout{margin-top:auto}
      .mobile-drawer-backdrop,.mobile-drawer{display:block}
      .work header:not(.mobile-header){display:none}
      .work{padding:14px 16px calc(34px + env(safe-area-inset-bottom))}
      .toolbar{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:8px;margin-bottom:12px}.toolbar .crumbs{grid-column:1/-1;grid-row:3;width:100%}.toolbar .search{grid-column:1/-1;grid-row:2;width:100%;min-width:0}.toolbar>button.secondary,.toolbar>.picker{grid-row:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .drive-toolbar>button.secondary,.drive-toolbar>.picker{width:100%;height:40px;margin:0}.drive-toolbar .picker input{width:100%;height:100%}.drive-toolbar .crumbs:has(button:only-child){display:none}.drive-drop .drive-drop-title{font-size:0}.drive-drop .drive-drop-title:after{content:'点击上方按钮选择文件上传';font-size:13px}
      .image-toolbar{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:8px;margin-bottom:12px}.image-toolbar .crumbs{grid-column:1/-1;grid-row:4;width:100%;margin:0}.image-toolbar .view-toggle{grid-column:1/-1;grid-row:2;width:100%}.image-toolbar .search{grid-column:1/-1;grid-row:3;width:100%;min-width:0}.image-toolbar>button.secondary{grid-row:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.image-toolbar .view-toggle button{height:36px}.image-drop{min-height:78px;padding:10px;margin-bottom:12px}.image-drop b{font-size:0}.image-drop b:after{content:'点击选择图片上传';font-size:13px}.image-drop small{font-size:11px}.image-card .image-actions,.image-list-row .image-list-actions{display:none}.image-card .image-actions.mobile-primary-actions,.image-list-row .image-list-actions.mobile-primary-actions{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;padding:8px 10px 10px}.image-card .image-actions.mobile-primary-actions button,.image-list-row .image-list-actions.mobile-primary-actions button{display:inline-flex!important;align-items:center;justify-content:center;gap:4px;width:100%;min-width:0;padding:0 6px;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.image-more-sheet{display:block;position:fixed;inset:0;z-index:30;background:#18181b66;opacity:0;pointer-events:none;transition:opacity .18s}.image-more-sheet.open{opacity:1;pointer-events:auto}.image-more-panel{position:absolute;inset:auto 0 0;background:#fff;border-radius:14px 14px 0 0;padding:16px 16px calc(16px + env(safe-area-inset-bottom));transform:translateY(105%);transition:transform .18s}.image-more-sheet.open .image-more-panel{transform:translateY(0)}.image-more-panel h3{margin:0 0 12px;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.image-more-panel button{width:100%;height:44px;border:0;border-top:1px solid var(--border);background:#fff;text-align:left;padding:0 4px}.image-more-panel button:last-child{color:var(--muted)}.image-more-panel .danger-action{color:var(--danger)}
      .image-selection-bar{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}.image-selection-bar .selection-count{grid-column:1/-1}.image-selection-bar .spacer{display:none}.image-selection-bar button{min-width:0;min-height:40px;padding:0 6px}.image-folder-card{min-height:120px;padding:12px;gap:5px}.image-folder-card>div:first-child{font-size:26px!important}.image-list .image-folder-card{min-height:60px}.image-list-row .image-list-actions.mobile-primary-actions{display:grid}
    }
    @media(min-width:921px){.mobile-drawer-backdrop,.mobile-drawer,.image-more-sheet{display:none!important}.mobile-more-button{display:none!important}}
  </style>
  <style>@media(max-width:920px){.image-card .image-actions.mobile-primary-actions .mobile-hidden-action,.image-list-row .image-list-actions.mobile-primary-actions .mobile-hidden-action{display:none!important}.image-card .image-actions.mobile-primary-actions .mobile-more-button,.image-list-row .image-list-actions.mobile-primary-actions .mobile-more-button{display:inline-flex!important}.image-toolbar .crumbs:has(button:only-child){display:none!important}}</style>
  <style>
    .management-bar{display:flex;align-items:center;gap:8px;min-height:42px;padding:8px 10px;margin-bottom:14px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;font-size:12px;font-weight:800}.management-bar .spacer{margin-right:auto}.management-bar[hidden]{display:none}.item-name-cell{min-width:0;display:flex;align-items:center;gap:6px}.item-name-cell .name{min-width:0;flex:1}.item-select,.drag-handle{width:28px;height:28px;flex:0 0 28px;border:1px solid var(--border);border-radius:7px;background:#fff;color:var(--muted);display:grid;place-items:center;padding:0}.item-select.selected{background:var(--accent);border-color:var(--accent);color:#fff}.drag-handle{cursor:grab;font-size:17px;touch-action:none}.drag-handle:active{cursor:grabbing}.row.selected,.image-folder-card.selected{border-color:#2563eb;box-shadow:inset 0 0 0 1px #2563eb}.sortable-ghost{opacity:.35;background:#dbeafe!important}.sortable-chosen{box-shadow:0 8px 24px #18181b22}.list .sort-group{display:block}.image-grid .sort-group{grid-column:1/-1;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.image-list .sort-group{display:grid;gap:8px}.image-folder-card,.image-list-row{position:relative}.image-folder-card>.item-select{position:absolute;left:10px;top:10px}.image-folder-card>.drag-handle,.image-card>.drag-handle,.image-list-row>.drag-handle{position:absolute;right:10px;top:10px;z-index:3}.move-modal{display:flex;flex-direction:column;max-height:min(700px,calc(100vh - 40px));overflow:hidden}.move-crumbs{display:flex;align-items:center;gap:5px;min-width:0;overflow-x:auto;margin:4px 0 12px;color:var(--faint)}.move-crumbs button{border:0;background:transparent;color:var(--muted);font-weight:760;padding:6px 2px;white-space:nowrap}.move-folders{display:grid;gap:7px;min-height:110px;max-height:330px;overflow:auto;padding:1px}.move-folder{width:100%;min-width:0;height:44px;border:1px solid var(--border);border-radius:8px;background:#fff;color:var(--text);display:flex;align-items:center;gap:9px;padding:0 11px;text-align:left}.move-folder span:last-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.conflict-choice{margin:14px 0 0}.conflict-choice select{height:40px;border:1px solid var(--border);border-radius:8px;background:#fff;padding:0 10px}.empty-group{display:none}
    @media(max-width:920px){.drag-handle{display:none}.item-name-cell{grid-area:name}.item-select{width:34px;height:34px;flex-basis:34px}.actions button,.actions.file-actions button{width:34px;height:34px}.management-bar{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}.management-bar .selection-count{grid-column:1/-1}.management-bar .spacer{display:none}.management-bar button{min-width:0;padding:0 6px}.list .sort-group{display:grid;gap:9px}.image-grid .sort-group{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.reorder-button{display:inline-flex!important}.move-modal{max-height:calc(100vh - 24px);padding:20px}.move-folders{max-height:calc(100vh - 310px)}}
    @media(max-width:560px){.image-grid .sort-group{grid-template-columns:minmax(0,1fr)}}
  </style>
  <style>
    [hidden]{display:none!important}
    @media(max-width:920px){.actions .mobile-drive-more-button{display:inline-flex!important}}
    @media(min-width:921px){.mobile-drive-more-button{display:none!important}}
    .list{overflow:visible}
    .head{border-radius:7px 7px 0 0}
    .head,.row{grid-template-columns:minmax(200px,1.8fr) 64px 80px 84px 76px 76px 136px 332px;gap:8px}
    .actions{display:flex;align-items:center;justify-content:flex-end;gap:0;flex-wrap:nowrap}
    .action-group{display:inline-flex;align-items:center;gap:4px}
    .action-group+.action-group{margin-left:8px;padding-left:8px;border-left:1px solid #e4e4e7}
    .actions button{position:relative;min-width:32px;width:auto;height:32px;padding:0 7px;border:1px solid transparent;border-radius:7px;background:transparent;color:#52525b;display:inline-flex;align-items:center;justify-content:center;gap:4px;font-size:12px;font-weight:700;line-height:1;transition:background .14s,color .14s,border-color .14s,transform .08s}
    .actions button svg{width:16px;height:16px;flex:none;display:block}
    .actions button .action-label{display:none;white-space:nowrap}
    .actions button:hover{background:#f4f4f5;border-color:#e4e4e7;color:#18181b}
    .actions button:active{transform:translateY(1px)}
    .actions button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
    .actions button:disabled{opacity:.42;cursor:not-allowed;pointer-events:none}
    .actions .action-group-share button{color:#2563eb}
    .actions .action-group-share button:hover{background:#eff6ff;border-color:#bfdbfe;color:#1d4ed8}
    .actions .action-group-edit button{color:#475569}
    .actions .action-group-edit button:hover{background:#f8fafc;border-color:#cbd5e1;color:#0f172a}
    .actions .action-group-danger button{color:#dc2626}
    .actions .action-group-danger button:hover{background:#fef2f2;border-color:#fecaca;color:#b91c1c}
    .actions button[data-tip]:hover::after,.actions button[data-tip]:focus-visible::after{content:attr(data-tip);position:absolute;bottom:calc(100% + 7px);left:50%;transform:translateX(-50%);padding:4px 8px;border-radius:6px;background:#18181b;color:#fff;font-size:11px;font-weight:700;white-space:nowrap;pointer-events:none;z-index:25;box-shadow:0 6px 16px #18181b29}
    .actions .action-group-danger button[data-tip]:hover::after,.actions .action-group-danger button[data-tip]:focus-visible::after{left:auto;right:0;transform:none}
    @media(min-width:1680px){.head,.row{grid-template-columns:minmax(220px,1.8fr) 68px 86px 88px 80px 80px 142px 468px}.actions button .action-label{display:inline}.actions button.action-compact .action-label{display:none}.actions button[data-tip]:not(.action-compact):hover::after,.actions button[data-tip]:not(.action-compact):focus-visible::after{display:none}}
    @media(max-width:920px){.head,.row{grid-template-columns:minmax(0,1fr) auto}.action-group{display:contents}.action-group+.action-group{margin:0;padding:0;border:0}.actions{gap:4px}.actions button,.actions.file-actions button{display:none;min-width:34px;width:34px;height:34px;padding:0}.actions button:first-child,.actions button:last-child,.actions.file-actions button:nth-child(2),.actions.file-actions button:nth-child(3){display:none}.actions .mobile-action-keep,.actions .reorder-button,.actions .mobile-drive-more-button{display:inline-flex!important}.actions button[data-tip]:hover::after,.actions button[data-tip]:focus-visible::after{display:none}}
  </style>
  <style>
    :root{
      --accent:#2563eb;--accent-hover:#1d4ed8;--accent-soft:#eff6ff;--accent-border:#bfdbfe;
      --bg:#f8fafc;--surface:#ffffff;--soft:#f1f5f9;
      --text:#18181b;--text-sub:#475569;--muted:#64748b;--faint:#94a3b8;
      --border:#e2e8f0;--border-subtle:#f1f5f9;
      --success:#059669;--success-soft:#ecfdf5;--danger:#dc2626;--danger-soft:#fef2f2;--danger-border:#fecaca;
      font-family:Inter,"Noto Sans SC",system-ui,-apple-system,sans-serif;
    }
    body{background:var(--bg);color:var(--text)}
    button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
    button svg,label svg,.nav svg,.ico svg,.drop svg,.image-drop svg,.search-wrap svg,.modal-close svg{display:block;flex:none}
    .brand{gap:10px;margin-bottom:20px;padding:2px 4px}
    .mark{width:36px;height:36px;border-radius:9px;background:var(--accent);color:#fff;display:grid;place-items:center;box-shadow:0 2px 8px #2563eb2e;flex:none}
    .mark svg{width:22px;height:22px}
    .brand span b{font-size:16px;letter-spacing:-.02em;line-height:1.2}
    .brand span small{font-size:11px;color:var(--muted)}
    .auth{min-height:100dvh;min-height:100vh;padding:20px;background:var(--bg)}
    .card{width:min(400px,100%);padding:28px;border:1px solid var(--border);border-radius:12px;background:var(--surface);box-shadow:0 8px 30px #0f172a0d}
    .card h1{font-size:21px;font-weight:800;margin:0 0 6px}
    .card p{font-size:13px;margin:0 0 18px;color:var(--muted)}
    .pw-wrap{position:relative;display:flex;align-items:center}
    .pw-wrap input{width:100%;padding-right:42px}
    .pw-toggle{position:absolute;right:6px;width:32px;height:32px;border:0;border-radius:6px;background:transparent;color:var(--muted);display:inline-flex;align-items:center;justify-content:center;padding:0}
    .pw-toggle:hover{background:var(--soft);color:var(--text)}
    .pw-toggle svg{width:17px;height:17px}
    .primary{background:var(--accent);color:#fff;border:1px solid var(--accent);height:36px;padding:0 13px;font-size:13px;font-weight:700;transition:background .14s,border-color .14s}
    .primary:hover{background:var(--accent-hover);border-color:var(--accent-hover)}
    .primary.full{height:44px;font-size:14px}
    .primary svg,.secondary svg,.icon svg{width:15px;height:15px}
    .secondary{background:var(--surface);border:1px solid var(--border);color:var(--text-sub);height:36px;padding:0 12px;font-size:13px;font-weight:650;transition:background .14s,border-color .14s,color .14s}
    .secondary:hover{background:var(--soft);border-color:#cbd5e1;color:var(--text)}
    .icon{width:36px;height:36px;border:1px solid var(--border);background:var(--surface);color:var(--text-sub);padding:0;transition:background .14s,color .14s,border-color .14s}
    .icon:hover{background:var(--soft);color:var(--text);border-color:#cbd5e1}
    .danger-primary{background:var(--danger)!important;border-color:var(--danger)!important;color:#fff!important}
    .danger-primary:hover{background:#b91c1c!important;border-color:#b91c1c!important}
    aside{width:220px;background:var(--surface);border-right:1px solid var(--border);padding:18px 12px 14px}
    .nav{height:38px;border-radius:8px;padding:0 11px;font-size:13px;font-weight:650;gap:9px;transition:background .14s,color .14s}
    .nav svg{width:17px;height:17px}
    .nav.active{background:var(--accent-soft);color:var(--accent);font-weight:700}
    .nav:not(.active){color:var(--text-sub)}
    .nav:not(.active):hover{background:var(--soft);color:var(--text)}
    .logout{border:1px solid transparent;height:38px;padding:0 11px;font-size:13px;color:var(--muted);gap:9px}
    .logout:hover{background:var(--danger-soft);color:var(--danger);border-color:var(--danger-border)}
    .work{padding:20px 26px 40px;background:var(--bg)}
    .work>header:not(.mobile-header){display:flex;align-items:center;justify-content:space-between;gap:14px;margin-bottom:14px;padding-bottom:12px;border-bottom:1px solid var(--border)}
    .header-title-row{display:flex;align-items:baseline;gap:12px;min-width:0;flex-wrap:wrap}
    .work>header:not(.mobile-header) h1{margin:0;font-size:20px;font-weight:800;letter-spacing:-.015em;line-height:1.2}
    .work>header:not(.mobile-header) p.muted{margin:0;font-size:12px;color:var(--muted);font-weight:600;font-variant-numeric:tabular-nums}
    .toolbar{gap:8px;margin-bottom:12px}
    .crumbs{gap:4px;font-size:13px;color:var(--faint)}
    .crumbs button{padding:5px 6px;border-radius:6px;font-size:13px;font-weight:650;color:var(--muted)}
    .crumbs button:hover{background:var(--soft);color:var(--text)}
    .crumbs button:last-child{color:var(--text);font-weight:750}
    .search-wrap{position:relative;display:inline-flex;align-items:center}
    .search-wrap svg{position:absolute;left:10px;width:15px;height:15px;color:var(--faint);pointer-events:none}
    .search-wrap .search{height:36px;padding:0 10px 0 32px;font-size:13px;border-color:var(--border);background:var(--surface);width:220px}
    .drop{min-height:58px;border:1.5px dashed #cbd5e1;background:var(--surface);border-radius:9px;padding:11px 16px;gap:12px;margin-bottom:14px;transition:border-color .15s,background .15s}
    .drop:hover,.drop.drag{border-color:var(--accent);background:var(--accent-soft)}
    .drop .drop-ico{width:32px;height:32px;border-radius:8px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center;flex:none}
    .drop .drop-ico svg{width:17px;height:17px}
    .drop span{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
    .drop .drive-drop-title{font-size:13px;font-weight:700;color:var(--text)}
    .drop small{font-size:12px;color:var(--muted)}
    .list{border:1px solid var(--border);border-radius:10px;background:var(--surface);box-shadow:0 1px 3px #0f172a08}
    .head{height:38px;background:#f8fafc;color:var(--muted);font-size:11px;font-weight:750;letter-spacing:.02em;border-radius:9px 9px 0 0}
    .row{min-height:54px;border-top:1px solid var(--border-subtle);transition:background .12s;font-variant-numeric:tabular-nums}
    .row:hover{background:#f8fafc}
    .row.selected{background:#eff6ff66}
    .ico{width:34px;height:34px;border-radius:8px;display:grid;place-items:center;flex:none}
    .ico svg{width:18px;height:18px}
    .ico-folder{background:#eff6ff;color:#2563eb}
    .ico-archive{background:#fffbeb;color:#d97706}
    .ico-pdf{background:#fef2f2;color:#dc2626}
    .ico-text{background:#f1f5f9;color:#475569}
    .ico-apk{background:#ecfdf5;color:#059669}
    .ico-exe{background:#eef2ff;color:#4f46e5}
    .ico-disc{background:#f5f3ff;color:#7c3aed}
    .ico-image{background:#f0f9ff;color:#0284c7}
    .ico-video{background:#faf5ff;color:#9333ea}
    .ico-audio{background:#f0fdfa;color:#0d9488}
    .ico-file{background:#f1f5f9;color:#475569}
    .ico-parent{background:#f1f5f9;color:#64748b}
    .name{gap:10px;padding:6px 0;min-width:0;overflow:hidden}
    .name>span:last-child{min-width:0;flex:1;overflow:hidden}
    .name b{display:block;font-size:13px;font-weight:650;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .name small{display:block;font-size:11px;color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .drag-handle{color:var(--faint);border-color:transparent;background:transparent}
    .drag-handle:hover{background:var(--soft);color:var(--text-sub);border-color:var(--border)}
    .drag-handle svg{width:15px;height:15px}
    .item-select{border-color:#cbd5e1}
    .privacy{height:26px;width:62px;font-size:11px;font-weight:700}
    .privacy.private{background:var(--soft);color:var(--text-sub)}
    .privacy.public{background:var(--success-soft);color:var(--success)}
    .limit-btn{height:26px;border-color:var(--border);color:var(--text-sub);font-size:11px;font-weight:650;padding:0 8px}
    .limit-btn:hover{border-color:var(--accent-border);color:var(--accent);background:var(--accent-soft)}
    .count-cell,.traffic-cell,.size-cell,.updated-cell{color:var(--text-sub);font-size:12px}
    .updated-cell{color:var(--muted)}
    .modal-backdrop{background:#0f172a59;backdrop-filter:blur(1px);z-index:50}
    .modal{border:1px solid var(--border);border-radius:12px;padding:22px 24px;box-shadow:0 20px 50px #0f172a26}
    .modal-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:8px}
    .modal-head h2{margin:0;font-size:17px;font-weight:800}
    .modal-close{width:30px;height:30px;border:0;border-radius:7px;background:transparent;color:var(--muted);display:inline-flex;align-items:center;justify-content:center;padding:0;flex:none}
    .modal-close:hover{background:var(--soft);color:var(--text)}
    .modal-close svg{width:16px;height:16px}
    .modal p{font-size:13px;color:var(--muted);margin:0 0 14px}
    .modal-err{margin:0 0 12px;padding:9px 11px;border-radius:8px;background:var(--danger-soft);border:1px solid var(--danger-border);color:var(--danger);font-size:12px;font-weight:650}
    .conflict-batch-opt{display:flex!important;flex-direction:row!important;align-items:center;gap:8px;margin:0 0 14px!important;font-size:13px;color:var(--text-sub);cursor:pointer;user-select:none}
    .conflict-batch-opt input{width:16px!important;height:16px!important;margin:0;accent-color:var(--accent);flex:none}
    .limit-field{grid-template-columns:minmax(0,1fr) 82px;border-color:var(--border);border-radius:8px;overflow:hidden}
    .limit-field select{height:44px;border:0;border-left:1px solid var(--border);background:var(--soft);color:var(--text);font:inherit;font-size:13px;font-weight:700;padding:0 10px;outline:none;cursor:pointer}
    .limit-hint{display:block;margin-top:6px;font-size:11px;color:var(--muted);font-weight:500}
    .task{padding:10px 13px;border-color:var(--border);border-radius:9px}
    .task-head{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:12px}
    .task-name{min-width:0;display:inline-flex;align-items:center;gap:7px;overflow:hidden}
    .task-name svg{width:15px;height:15px;color:var(--accent)}
    .task-name b{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .task-status{white-space:nowrap;color:var(--muted);font-weight:650;font-variant-numeric:tabular-nums}
    .task-status.done{color:var(--success)}
    .task-status.failed{color:var(--danger)}
    .toast{z-index:60;background:#0f172a;color:#fff;border-radius:9px;padding:0 15px;min-height:40px;font-size:13px;font-weight:650;box-shadow:0 10px 28px #0f172a33}
    .alert{border-color:var(--danger-border);background:var(--danger-soft);color:var(--danger);justify-content:space-between}
    .alert button{border:0;background:transparent;color:var(--danger);width:26px;height:26px;border-radius:6px;display:inline-flex;align-items:center;justify-content:center;padding:0}
    .alert button:hover{background:#fee2e2}
    .image-more-panel button{display:flex;align-items:center;gap:10px;font-size:14px;font-weight:600;color:var(--text)}
    .image-more-panel button svg{width:17px;height:17px;color:var(--text-sub)}
    .image-more-panel button.sheet-share svg{color:var(--accent)}
    .image-more-panel button.danger-action svg{color:var(--danger)}
    .image-more-panel button:last-child{justify-content:center;color:var(--muted);font-weight:650}
    .image-drop{min-height:84px;border:1.5px dashed #cbd5e1;background:var(--surface);border-radius:10px;padding:14px 16px;margin-bottom:14px;display:flex;align-items:center;justify-content:center;gap:12px;text-align:left}
    .image-drop:hover,.image-drop.drag{border-color:var(--accent);background:var(--accent-soft)}
    .image-drop .drop-ico{width:36px;height:36px;border-radius:8px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center;flex:none}
    .image-drop .drop-ico svg{width:18px;height:18px}
    .image-drop-text{display:grid;gap:2px}
    .image-drop b{font-size:13px;font-weight:700;color:var(--text)}
    .image-drop small{font-size:12px;color:var(--muted)}
    .view-toggle{background:var(--soft);border:1px solid var(--border);border-radius:8px;padding:2px}
    .view-toggle button{height:30px;display:inline-flex;align-items:center;gap:5px;font-weight:650;color:var(--text-sub)}
    .view-toggle button svg{width:14px;height:14px}
    .view-toggle button.active{background:var(--surface);color:var(--accent);font-weight:750}
    .image-grid .sort-group{grid-template-columns:repeat(auto-fill,minmax(220px,260px))}
    .image-card{border-color:var(--border);border-radius:10px;transition:border-color .14s,box-shadow .14s}
    .image-card:hover{border-color:#cbd5e1;box-shadow:0 4px 14px #0f172a0d}
    .image-folder-card{border-color:var(--border);border-radius:10px;cursor:pointer;transition:border-color .14s,box-shadow .14s}
    .image-folder-card:hover{border-color:var(--accent-border);box-shadow:0 4px 14px #2563eb14}
    .image-folder-ico{width:44px;height:44px;border-radius:10px;background:var(--accent-soft);color:var(--accent);display:grid;place-items:center}
    .image-folder-ico svg{width:22px;height:22px}
    .image-list .image-folder-card{min-height:62px;display:grid;grid-template-columns:28px 28px 40px minmax(0,1fr) auto;grid-template-areas:"select drag icon name actions";align-items:center;justify-items:start;gap:10px;padding:8px 12px;text-align:left}
    .image-list .image-folder-card>.item-select{position:static;left:auto;top:auto;grid-area:select}
    .image-list .image-folder-card>.drag-handle{position:static;right:auto;top:auto;grid-area:drag}
    .image-list .image-folder-card>.image-folder-ico{grid-area:icon;width:36px;height:36px;border-radius:8px}
    .image-list .image-folder-card>.image-folder-ico svg{width:18px;height:18px}
    .image-list .image-folder-card>b{grid-area:name;align-self:start;padding-top:2px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .image-list .image-folder-card>small{grid-area:name;align-self:end;padding-top:22px;font-size:11px}
    .image-list .image-folder-card>.image-actions{grid-area:actions;padding:0;justify-content:flex-end;flex-wrap:nowrap}
    .image-list-row{grid-template-columns:28px 28px 52px minmax(0,1fr) 82px 138px minmax(0,330px);border-color:var(--border);border-radius:9px;transition:background .12s,border-color .12s}
    .image-list-row>.drag-handle{position:static;right:auto;top:auto;grid-column:2}
    .image-list-row>img{grid-column:3}
    .image-list-row:hover{background:#f8fafc;border-color:#cbd5e1}
    .image-actions .secondary,.image-list-actions .secondary{height:30px;padding:0 8px;font-size:11px;gap:4px}
    .image-actions .secondary svg,.image-list-actions .secondary svg{width:13px;height:13px}
    .image-actions .share-tint,.image-list-actions .share-tint{color:var(--accent);border-color:#dbeafe;background:#eff6ff66}
    .image-actions .share-tint:hover,.image-list-actions .share-tint:hover{background:var(--accent-soft);border-color:var(--accent-border)}
    .image-preview-backdrop{background:#0f172acc}
    .image-close{top:8px;right:8px;width:36px;height:36px;border-radius:99px;box-shadow:0 4px 16px #00000040}
    @media(max-width:920px){.image-drop{min-height:68px;padding:12px}.image-drop b{font-size:0}.image-drop b:after{content:'点击选择图片上传';font-size:13px;font-weight:700;color:var(--text)}}
    @media(min-width:921px){
      .mobile-header{display:none!important}
      .mobile-nav{display:none!important}
    }
    @media(max-width:920px){
      .image-grid .sort-group{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
      .image-list .image-folder-card{grid-template-columns:34px 36px minmax(0,1fr);grid-template-areas:"select icon name" "actions actions actions";row-gap:8px}
      .image-list .image-folder-card>.image-actions{justify-content:flex-start;flex-wrap:wrap;width:100%}
      .image-list-row{grid-template-columns:32px 48px minmax(0,1fr);grid-template-areas:"select thumb name" "select thumb meta" "actions actions actions"}
      .image-list-row>img{grid-column:auto;grid-area:thumb}
      .work>header:not(.mobile-header){display:none!important}
      .mobile-header{display:flex!important;align-items:center;gap:10px;margin-bottom:12px!important;padding:4px 0 10px;border-bottom:1px solid var(--border)}
      .mobile-header .mobile-title b{font-size:17px;font-weight:800}
      .search-wrap{grid-column:1/-1;grid-row:2;width:100%}
      .search-wrap .search{width:100%;height:38px}
      .image-toolbar .search-wrap{grid-column:1/-1;grid-row:3;width:100%}
      .drop{min-height:52px;padding:10px 12px}
      .drop .drive-drop-title{font-size:0}
      .drop .drive-drop-title:after{content:'点击上方按钮选择文件上传';font-size:13px;font-weight:650;color:var(--text-sub)}
      .row{min-height:68px;padding:10px 12px;border-radius:10px;border-color:var(--border)}
      .row .size-cell{padding-left:44px;font-size:11px;color:var(--muted)}
      .actions,.actions.file-actions{gap:6px}
      .actions button,.actions.file-actions button{min-width:36px;min-height:36px;width:36px;height:36px}
      .image-folder-card>.image-actions{justify-content:center}
      .toast{left:16px;right:16px;bottom:calc(16px + env(safe-area-inset-bottom));justify-content:center}
    }
    @media(max-width:560px){
      .image-grid .sort-group{grid-template-columns:minmax(0,1fr)}
      .image-thumb{max-height:220px}
    }
  </style>
</head>
<body><div id="app" class="splash">正在载入...</div>
<script src="/vendor/sortablejs/Sortable.min.js"></script>
<script>
const S={view:"loading",siteName:"dx-wp",username:"",loginUser:"",role:"",csrfToken:"",folders:[],files:[],imageFiles:[],imageFolders:[],folder:"root",imageFolder:"root",search:"",error:"",toast:"",toastPriorityUntil:0,stats:{totalFiles:0,totalBytes:0},uploads:[],uploadQueue:[],uploading:false,limitModal:null,driveModal:null,driveMoreModal:null,imagePreview:null,imageDeleteModal:null,imageBatchDeleteModal:false,imageMoveModal:null,imageMoreModal:null,imageFolderModal:null,imageFolderDeleteModal:null,moveModal:null,uploadConflict:null,sharePending:new Set(),driveSelected:new Set(),selectedImageIds:new Set(),selectedImageFolderIds:new Set(),imageViewMode:localStorage.getItem("r2_image_view_mode")==="list"?"list":"grid",sortables:[],sortPending:Promise.resolve()};
const $=id=>document.getElementById(id), app=$("app");
const ICONS={move:'<path d="M2 9V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H20a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-1"/><path d="M2 13h10"/><path d="m9 16 3-3-3-3"/>',up:'<path d="m18 15-6-6-6 6"/>',down:'<path d="m6 9 6 6 6-6"/>',download:'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',link:'<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',sharePage:'<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',shareFolder:'<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" x2="15.42" y1="13.51" y2="17.49"/><line x1="15.41" x2="8.59" y1="6.51" y2="10.49"/>',rename:'<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="m15 5 4 4"/>',delete:'<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',more:'<circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.5" fill="currentColor" stroke="none"/><circle cx="5" cy="12" r="1.5" fill="currentColor" stroke="none"/>',drive:'<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',image:'<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',logOut:'<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/>',refresh:'<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',menu:'<line x1="4" x2="20" y1="12" y2="12"/><line x1="4" x2="20" y1="6" y2="6"/><line x1="4" x2="20" y1="18" y2="18"/>',search:'<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',folderPlus:'<path d="M12 10v6"/><path d="M9 13h6"/><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',upload:'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',uploadCloud:'<path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242"/><path d="M12 12v9"/><path d="m16 16-4-4-4 4"/>',grip:'<circle cx="9" cy="6" r="1.1" fill="currentColor" stroke="none"/><circle cx="15" cy="6" r="1.1" fill="currentColor" stroke="none"/><circle cx="9" cy="12" r="1.1" fill="currentColor" stroke="none"/><circle cx="15" cy="12" r="1.1" fill="currentColor" stroke="none"/><circle cx="9" cy="18" r="1.1" fill="currentColor" stroke="none"/><circle cx="15" cy="18" r="1.1" fill="currentColor" stroke="none"/>',parent:'<polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/>',file:'<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',archive:'<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 12h.01"/><path d="M10 16h.01"/><path d="M10 8h.01"/>',pdf:'<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M9 15h6"/><path d="M9 11h3"/>',apk:'<rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/>',exe:'<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',disc:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',video:'<rect width="18" height="14" x="3" y="5" rx="2"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/>',audio:'<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',eye:'<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',eyeOff:'<path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/>',x:'<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',grid:'<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',list:'<line x1="8" x2="21" y1="6" y2="6"/><line x1="8" x2="21" y1="12" y2="12"/><line x1="8" x2="21" y1="18" y2="18"/><line x1="3" x2="3.01" y1="6" y2="6"/><line x1="3" x2="3.01" y1="12" y2="12"/><line x1="3" x2="3.01" y1="18" y2="18"/>',code:'<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',check:'<polyline points="20 6 9 17 4 12"/>',brand:'<path d="M4 9.5a2 2 0 0 1 2-2h3.6l1.7 2H18a2 2 0 0 1 2 2v6.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-8.5z"/><path d="M9 14.5h6"/>'};
function svgIcon(name){return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]||""}</svg>`}
function brandMarkHtml(){return `<span class="mark" aria-hidden="true">${svgIcon("brand")}</span>`}
function fileVisualMeta(name,mime){const ext=(String(name||"").match(/\.([^.]+)$/)?.[1]||"").toLowerCase(),ct=String(mime||"").toLowerCase();if(["zip","rar","7z","tar","gz","bz2","xz"].includes(ext))return{icon:"archive",cls:"ico-archive"};if(ext==="pdf"||ct==="application/pdf")return{icon:"pdf",cls:"ico-pdf"};if(["txt","md","log","json","csv","xml","yml","yaml","ini"].includes(ext)||ct.startsWith("text/"))return{icon:"sharePage",cls:"ico-text"};if(ext==="apk"||ct.includes("android.package"))return{icon:"apk",cls:"ico-apk"};if(["exe","msi","dmg","deb","rpm","appimage"].includes(ext))return{icon:"exe",cls:"ico-exe"};if(["iso","img","wim","vhd","vhdx"].includes(ext))return{icon:"disc",cls:"ico-disc"};if(["jpg","jpeg","png","webp","gif","bmp","svg","avif"].includes(ext)||ct.startsWith("image/"))return{icon:"image",cls:"ico-image"};if(["mp4","mkv","mov","webm","avi","flv"].includes(ext)||ct.startsWith("video/"))return{icon:"video",cls:"ico-video"};if(["mp3","wav","flac","ogg","aac","m4a"].includes(ext)||ct.startsWith("audio/"))return{icon:"audio",cls:"ico-audio"};return{icon:"file",cls:"ico-file"}}
function modalHeader(title,closeCall){return `<div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="modal-close" onclick="${closeCall}" title="关闭" aria-label="关闭">${svgIcon("x")}</button></div>`}
function togglePw(btn){const inp=btn.previousElementSibling;if(!inp)return;const show=inp.type==="password";inp.type=show?"text":"password";btn.setAttribute("aria-label",show?"隐藏密码":"显示密码");btn.title=show?"隐藏密码":"显示密码";btn.innerHTML=svgIcon(show?"eyeOff":"eye")}
function formatExactDecimal(val,digits=6){return Number(val.toFixed(digits)).toString()}
function limitPartsFromBytes(bytes){if(bytes==null)return{value:"",unit:"GB"};if(bytes===0)return{value:"0",unit:"GB"};const GB=1024**3,MB=1024**2,KB=1024;if(bytes>=GB)return{value:formatExactDecimal(bytes/GB,6),unit:"GB"};if(bytes>=MB)return{value:formatExactDecimal(bytes/MB,6),unit:"MB"};if(bytes>=KB)return{value:formatExactDecimal(bytes/KB,6),unit:"KB"};return{value:String(bytes),unit:"B"}}
function actionBtn(icon,title,onClick,cls="",label=""){return `<button type="button" class="${cls}" onclick="${onClick}" title="${esc(title)}" aria-label="${esc(title)}" data-tip="${esc(title)}">${svgIcon(icon)}${label?`<span class="action-label">${esc(label)}</span>`:""}</button>`}
init();
function getCsrfToken(){if(S.csrfToken)return S.csrfToken;const m=document.cookie.match(/(?:^|;\s*)dx_csrf=([^;]+)/);return m?decodeURIComponent(m[1]):""}
async function init(){try{const st=await api("/api/status");S.siteName=st.siteName;document.title=S.siteName;if(!st.initialized){S.view="init";return render()}try{const me=await api("/api/me");S.username=me.username;S.role=me.role;S.csrfToken=me.csrfToken||getCsrfToken();S.view="drive";await refresh()}catch{S.view="login";render()}}catch(e){S.error=e.message;S.view="login";render()}}
async function refresh(){const [folders,files,stats]=await Promise.all([api("/api/drive/folders"),api(`/api/drive/files?folderId=${enc(S.folder)}`),api("/api/stats")]);S.folders=folders;S.files=files;S.stats=stats;render()}
async function refreshImageHost(preserveScroll=false){const scroll=preserveScroll?imageScrollTop():0;const [folders,files]=await Promise.all([api("/api/image-host/folders"),api(`/api/image-host/files?folderId=${enc(S.imageFolder)}`)]);S.imageFolders=folders;S.imageFiles=files;S.selectedImageIds=new Set([...S.selectedImageIds].filter(id=>files.some(f=>f.id===id)));S.selectedImageFolderIds=new Set([...S.selectedImageFolderIds].filter(id=>folders.some(f=>f.id===id&&f.parentId===S.imageFolder)));render();if(preserveScroll)requestAnimationFrame(()=>restoreImageScroll(scroll))}
function goDrive(){S.view="drive";S.search="";S.error="";clearAllSelections();refresh()}
function goImageHost(){S.view="imageHost";S.search="";S.error="";clearAllSelections();refreshImageHost()}
function render(){destroySortables();if(S.view==="init") return auth(true); if(S.view==="login") return auth(false); if(S.view==="drive") return drive(); if(S.view==="imageHost") return imageHost(); app.innerHTML="正在载入..."}
function auth(init){app.className="auth";app.innerHTML=`<form class="card" id="${init?"initForm":"loginForm"}"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>私人网盘</small></span></div><h1>${init?"创建系统管理员":"登录网盘"}</h1><p>${init?"首次部署需要创建管理员账户。":"使用管理员账户进入私人空间。"}</p>${S.error?`<div class="alert"><span>${esc(S.error)}</span></div>`:""}<label><span>用户名</span><input name="username" value="${esc(S.loginUser)}" autocomplete="username" minlength="3" maxlength="32" required></label><label><span>密码</span><span class="pw-wrap"><input name="password" type="password" autocomplete="${init?"new-password":"current-password"}" minlength="${init?10:1}" required><button type="button" class="pw-toggle" onclick="togglePw(this)" title="显示密码" aria-label="显示密码">${svgIcon("eye")}</button></span></label><button class="primary full">${init?"完成初始化":"确认登录"}</button></form>`;$(init?"initForm":"loginForm").onsubmit=init?submitInit:submitLogin}
function navHtml(active){return `<nav class="nav-group"><button type="button" class="nav ${active==="drive"?"active":""}" onclick="closeDrawer();goDrive()">${svgIcon("drive")}<span>我的网盘</span></button><button type="button" class="nav ${active==="imageHost"?"active":""}" onclick="closeDrawer();goImageHost()">${svgIcon("image")}<span>我的图床</span></button></nav>`}
function drawerHtml(active){return `<div class="mobile-drawer-backdrop" id="drawerBackdrop" onclick="closeDrawer()"></div><aside class="mobile-drawer" id="mobileDrawer"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml(active)}<div class="drawer-divider"></div><button type="button" class="nav drawer-refresh" onclick="closeDrawer();${active==="drive"?"refresh()":"refreshImageHost(true)"}">${svgIcon("refresh")}<span>刷新</span></button><button type="button" class="secondary logout drawer-logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside>`}
function mobileHeader(title,summary,refreshCall,active){return `<header class="mobile-header"><button type="button" class="icon mobile-menu-button" onclick="openDrawer()" aria-label="打开导航">${svgIcon("menu")}</button><div class="mobile-title"><b>${esc(title)}</b><small>${esc(summary)}</small></div><button type="button" class="icon" onclick="${refreshCall}" title="刷新" aria-label="刷新">${svgIcon("refresh")}</button></header>`}
function openDrawer(){const drawer=$("mobileDrawer"),backdrop=$("drawerBackdrop");if(!drawer||!backdrop)return;drawer.classList.add("open");backdrop.classList.add("open");document.body.classList.add("drawer-open")}
function closeDrawer(){const drawer=$("mobileDrawer"),backdrop=$("drawerBackdrop");if(drawer)drawer.classList.remove("open");if(backdrop)backdrop.classList.remove("open");document.body.classList.remove("drawer-open")}
function drive(){
  app.className="";
  const folders=S.folders.filter(x=>x.parentId===S.folder);
  const files=S.files;
  app.innerHTML=`<main class="shell"><aside><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml("drive")}<button type="button" class="secondary logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside><section class="work"><header><div class="header-title-row"><h1>我的网盘</h1><p class="muted">共 ${S.stats.totalFiles} 个文件 · ${fmtSize(S.stats.totalBytes)}</p></div><button type="button" class="icon" onclick="refresh()" title="刷新" aria-label="刷新">${svgIcon("refresh")}</button></header>${S.error?`<div class="alert"><span>${esc(S.error)}</span><button type="button" onclick="S.error='';render()" aria-label="关闭">${svgIcon("x")}</button></div>`:""}<section class="toolbar drive-toolbar"><div class="crumbs">${crumbs()}</div><span class="search-wrap">${svgIcon("search")}<input class="search" id="search" placeholder="搜索当前文件夹" value="${esc(S.search)}"></span><button type="button" class="secondary" onclick="newFolder()">${svgIcon("folderPlus")}<span>新建文件夹</span></button><label class="primary picker">${svgIcon("upload")}<span>上传文件</span><input id="fileInput" type="file" multiple></label></section>${managementBar("drive")}<section class="uploads" id="driveUploads"></section><section id="drop" class="drop drive-drop"><span class="drop-ico" aria-hidden="true">${svgIcon("uploadCloud")}</span><span><b class="drive-drop-title">拖放文件到这里上传</b><small>上传到当前文件夹</small></span></section><div class="list-scroll"><section class="list"><div class="head"><span>名称</span><span>下载次数</span><span>下载流量</span><span>流量限制</span><span>大小</span><span>访问</span><span>更新时间</span><span>操作</span></div>${S.folder!=="root"?parentRow():""}<div class="sort-group drive-folder-group" data-sort-type="folder">${folders.map(folderRow).join("")}</div><div class="sort-group drive-file-group" data-sort-type="file">${files.map(fileRow).join("")}</div><div class="empty drive-empty" ${folders.length||files.length?"hidden":""}>这个文件夹是空的</div></section></div></section>${limitModal()}${driveModalHtml()}${moveModalHtml()}${uploadConflictModalHtml()}<div class="toast" id="appToast" ${S.toast?"":"hidden"}>${esc(S.toast)}</div></main>`;
  document.querySelector(".drive-empty")?.insertAdjacentHTML("afterend",'<div class="empty search-empty" hidden>没有找到匹配内容</div>');
  app.insertAdjacentHTML("afterbegin",drawerHtml("drive"));
  if(S.driveMoreModal)app.insertAdjacentHTML("beforeend",driveMoreSheet());
  document.querySelector(".work>header").insertAdjacentHTML("afterend",mobileHeader("我的网盘",`共 ${S.stats.totalFiles} 个文件 · ${fmtSize(S.stats.totalBytes)}`,"refresh()","drive"));
  updateUploadDom();
  filterVisibleItems();
  initSortables("drive");
  $("search").oninput=e=>{S.search=e.target.value;filterVisibleItems();initSortables("drive")};
  $("fileInput").onchange=e=>{enqueueDriveFiles(e.target.files);e.target.value=""};
  if(S.limitModal)$("limitForm").onsubmit=saveDownloadLimit;
  if(S.driveModal&&$("driveActionForm"))$("driveActionForm").onsubmit=submitDriveModal;
  document.onkeydown=e=>{if(e.key!=="Escape")return;if(document.querySelector(".mobile-drawer.open")){closeDrawer();return}if(S.uploadConflict)resolveUploadConflict("cancel");else if(S.driveMoreModal)closeDriveMore();else if(S.moveModal)closeMove();else if(S.limitModal)closeDownloadLimit();else if(S.driveModal)closeDriveModal()};
  const d=$("drop");d.ondragover=e=>{e.preventDefault();d.classList.add("drag")};d.ondragleave=()=>d.classList.remove("drag");d.ondrop=e=>{e.preventDefault();d.classList.remove("drag");enqueueDriveFiles(e.dataTransfer.files)};
}
function imageHost(){
  app.className="";
  const files=S.imageFiles;
  const folders=S.imageFolders.filter(x=>x.parentId===S.imageFolder);
  const visibleFiles=files.filter(x=>x.name.toLowerCase().includes(S.search.toLowerCase()));
  const allSelected=visibleFiles.length>0&&visibleFiles.every(f=>S.selectedImageIds.has(f.id));
  const view=S.imageViewMode==="list"?"list":"grid";
  app.innerHTML=`<main class="shell"><aside><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml("imageHost")}<button type="button" class="secondary logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside><section class="work"><header><div class="header-title-row"><h1>我的图床</h1><p class="muted">${files.length} 张图片</p></div><button type="button" class="icon" onclick="refreshImageHost()" title="刷新" aria-label="刷新">${svgIcon("refresh")}</button></header>${S.error?`<div class="alert"><span>${esc(S.error)}</span><button type="button" onclick="S.error='';render()" aria-label="关闭">${svgIcon("x")}</button></div>`:""}<section class="image-toolbar"><div class="crumbs">${imageCrumbs()}</div><div class="view-toggle"><button type="button" class="${view==="grid"?"active":""}" onclick="setImageViewMode('grid')">${svgIcon("grid")}<span>图片模式</span></button><button type="button" class="${view==="list"?"active":""}" onclick="setImageViewMode('list')">${svgIcon("list")}<span>列表模式</span></button></div><button type="button" class="secondary" onclick="openImageFolderCreate()">${svgIcon("folderPlus")}<span>新建文件夹</span></button><button type="button" id="imageSelectAll" class="secondary" onclick="toggleSelectAll()">${allSelected?"取消全选":"全选"}</button><span class="search-wrap">${svgIcon("search")}<input class="search" id="imageSearch" placeholder="搜索当前目录" value="${esc(S.search)}"></span></section>${managementBar("image_host")}<section class="image-drop" id="imageDrop" tabindex="0" role="button"><span class="drop-ico" aria-hidden="true">${svgIcon("uploadCloud")}</span><div class="image-drop-text"><b>拖拽图片到这里上传</b><small>或点击选择图片（JPG、JPEG、PNG、WEBP、GIF）</small></div><input id="imageFileInput" type="file" accept=".jpg,.jpeg,.png,.webp,.gif,image/jpeg,image/png,image/webp,image/gif" multiple></section><section class="uploads image-uploads" id="imageUploads"></section><section class="${view==="list"?"image-list":"image-grid"}"><div class="sort-group image-folder-group" data-sort-type="folder">${folders.map(imageFolderCard).join("")}</div><div class="sort-group image-file-group" data-sort-type="file">${files.map(view==="list"?imageListRow:imageCard).join("")}</div><div class="empty image-empty" ${folders.length||files.length?"hidden":""}>还没有图片</div></section></section>${imagePreviewModal()}${imageDeleteModal()}${imageFolderModal()}${imageFolderDeleteModal()}${batchDeleteModal()}${moveModalHtml()}${uploadConflictModalHtml()}<div class="toast" id="appToast" ${S.toast?"":"hidden"}>${esc(S.toast)}</div></main>`;
  document.querySelector(".image-empty")?.insertAdjacentHTML("afterend",'<div class="empty search-empty" hidden>没有找到匹配内容</div>');
  app.insertAdjacentHTML("afterbegin",drawerHtml("imageHost"));
  document.querySelector(".work>header").insertAdjacentHTML("afterend",mobileHeader("我的图床",`${files.length} 张图片`,"refreshImageHost()","imageHost"));
  if(S.imageMoreModal)app.insertAdjacentHTML("beforeend",imageMoreSheet());
  updateUploadDom();
  filterVisibleItems();
  initSortables("image_host");
  $("imageSearch").oninput=e=>{S.search=e.target.value;filterVisibleItems();updateImageSelectionDom();initSortables("image_host")};
  const drop=$("imageDrop"),input=$("imageFileInput");
  drop.onclick=()=>input.click();
  drop.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();input.click()}};
  input.onchange=e=>{enqueueImageFiles(e.target.files);e.target.value=""};
  drop.ondragenter=e=>{e.preventDefault();drop.classList.add("drag")};
  drop.ondragover=e=>{e.preventDefault();e.dataTransfer.dropEffect="copy";drop.classList.add("drag")};
  drop.ondragleave=e=>{e.preventDefault();drop.classList.remove("drag")};
  drop.ondrop=e=>{e.preventDefault();e.stopPropagation();drop.classList.remove("drag");enqueueImageFiles(e.dataTransfer.files)};
  bindImageModal();
}
async function submitInit(e){e.preventDefault();const btn=e.target.querySelector("button.primary");if(btn){if(btn.disabled)return;btn.disabled=true;btn.textContent="初始化中..."}const creds=fd(e);S.loginUser=creds.username;try{const me=await api("/api/initialize",{method:"POST",body:JSON.stringify(creds)});S.error="";S.loginUser="";S.username=me.username;S.role=me.role;S.csrfToken=me.csrfToken||getCsrfToken();S.view="drive";await refresh()}catch(err){S.error=err.message;render()}}
async function submitLogin(e){e.preventDefault();const btn=e.target.querySelector("button.primary");if(btn){if(btn.disabled)return;btn.disabled=true;btn.textContent="登录中..."}const creds=fd(e);S.loginUser=creds.username;try{const me=await api("/api/login",{method:"POST",body:JSON.stringify(creds)});S.error="";S.loginUser="";S.username=me.username;S.role=me.role;S.csrfToken=me.csrfToken||getCsrfToken();S.view="drive";await refresh()}catch(err){S.error=err.message;render()}}
async function logout(){closeDrawer();try{await api("/api/logout",{method:"POST"})}catch{}S.csrfToken="";S.view="login";S.error="";S.search="";S.folder="root";S.imageFolder="root";S.files=[];S.folders=[];S.imageFiles=[];S.imageFolders=[];S.uploads=[];S.uploadQueue=[];S.limitModal=null;S.driveModal=null;S.driveMoreModal=null;if(S.uploadConflict){S.uploadConflict.resolve("cancel");S.uploadConflict=null}S.moveModal=null;S.imagePreview=null;S.imageDeleteModal=null;S.imageBatchDeleteModal=false;S.imageMoreModal=null;S.imageFolderModal=null;S.imageFolderDeleteModal=null;clearAllSelections();render()}
function openDriveInput(kind,id,name){S.driveModal={mode:"input",kind,id:id||null,name:name||""};renderPreservingScroll();focusWithoutScroll("driveActionName")}
function openDriveConfirm(kind,id,name){S.driveModal={mode:"confirm",kind,id,name:name||""};renderPreservingScroll()}
function closeDriveModal(){S.driveModal=null;renderPreservingScroll()}
function driveModalHtml(){const m=S.driveModal;if(!m)return"";const title=m.kind==="newFolder"?"新建文件夹":m.kind==="renameFolder"?"重命名文件夹":m.kind==="renameFile"?"重命名文件":"确认操作";const promptText=m.kind==="deleteFolder"?`删除空文件夹「${m.name}」？`:m.kind==="deleteFile"?`永久删除「${m.name}」？此操作无法恢复。`:"";return `<div class="modal-backdrop" onclick="if(event.target===this)closeDriveModal()"><form class="modal" id="driveActionForm">${modalHeader(title,"closeDriveModal()")}${m.error?`<div class="modal-err" role="alert">${esc(m.error)}</div>`:""}${m.mode==="input"?`<label><span>名称</span><input id="driveActionName" maxlength="180" value="${esc(m.name)}" required></label>`:`<p>${esc(promptText)}</p>`}<div class="modal-actions"><button type="button" class="secondary" onclick="closeDriveModal()">取消</button><button type="submit" class="primary ${m.mode==="confirm"?"danger-primary":""}">${m.mode==="confirm"?"删除":"确定"}</button></div></form></div>`}
async function submitDriveModal(e){e.preventDefault();const m=S.driveModal;if(!m)return;const btn=e.target.querySelector('button[type="submit"]');if(btn){if(btn.disabled)return;btn.disabled=true}const name=m.mode==="input"?String($("driveActionName").value||"").trim():"";if(m.mode==="input"&&!name){if(btn)btn.disabled=false;return}try{if(m.kind==="newFolder")await api("/api/drive/folders",{method:"POST",body:JSON.stringify({name,parentId:S.folder})});else if(m.kind==="renameFolder")await api(`/api/drive/folders/${enc(m.id)}`,{method:"PATCH",body:JSON.stringify({name})});else if(m.kind==="renameFile")await api(`/api/drive/files/${enc(m.id)}`,{method:"PATCH",body:JSON.stringify({name})});else if(m.kind==="deleteFolder")await api(`/api/drive/folders/${enc(m.id)}`,{method:"DELETE"});else if(m.kind==="deleteFile")await api(`/api/drive/files/${enc(m.id)}`,{method:"DELETE"});S.driveModal=null;S.error="";toast(m.kind.startsWith("delete")?"已删除":m.kind.startsWith("rename")?"已重命名":"文件夹已创建");await refresh()}catch(e){if(m.mode==="input"){S.driveModal={...m,name,error:e.message};renderPreservingScroll();focusWithoutScroll("driveActionName")}else{S.driveModal=null;S.error=e.message;render()}}}
function newFolder(){openDriveInput("newFolder",null,"")}
function renameFolder(id){const f=S.folders.find(x=>x.id===id);if(f)openDriveInput("renameFolder",id,f.name)}
function deleteFolder(id){const f=S.folders.find(x=>x.id===id);if(f)openDriveConfirm("deleteFolder",id,f.name)}
function renameFile(id){const f=S.files.find(x=>x.id===id);if(f)openDriveInput("renameFile",id,f.name)}
function setDownloadLimit(id){const f=S.files.find(x=>x.id===id);if(!f)return;const parts=limitPartsFromBytes(f.downloadLimitBytes);S.limitModal={id,value:parts.value,unit:parts.unit,origBytes:f.downloadLimitBytes,origValue:parts.value,origUnit:parts.unit};renderPreservingScroll();focusWithoutScroll("limitInput")}
function closeDownloadLimit(){S.limitModal=null;renderPreservingScroll()}
async function saveDownloadLimit(e){e.preventDefault();const m=S.limitModal;if(!m)return;const btn=e.target.querySelector("button.primary");if(btn){if(btn.disabled)return;btn.disabled=true}const text=String($("limitInput").value||"").trim(),unit=$("limitUnit")?.value||"GB";let limit=null;if(text!==""){if(text===m.origValue&&unit===m.origUnit&&m.origBytes!=null){limit=m.origBytes}else{const num=Number(text);if(!Number.isFinite(num)||num<0){if(btn)btn.disabled=false;toast("流量限制必须是非负数字",true);return}const mult=unit==="GB"?1024**3:unit==="MB"?1024**2:unit==="KB"?1024:1;limit=Math.round(num*mult)}}try{const row=await api(`/api/drive/files/${enc(m.id)}`,{method:"PATCH",body:JSON.stringify({downloadLimitBytes:limit})});const i=S.files.findIndex(x=>x.id===m.id);if(i>=0)S.files[i]=row;S.limitModal=null;S.error="";toast(limit==null?"流量限制已取消":"流量限制已设置");renderPreservingScroll()}catch(e){if(btn)btn.disabled=false;toast(e.message||"保存失败",true)}}
function deleteFile(id){const f=S.files.find(x=>x.id===id);if(f)openDriveConfirm("deleteFile",id,f.name)}
async function togglePublic(id){const f=S.files.find(x=>x.id===id);try{await api(`/api/drive/files/${enc(id)}/public`,{method:"PATCH",body:JSON.stringify({isPublic:!f.isPublic})});S.error="";toast(!f.isPublic?"公开链接已生成":"文件已设为私密");await refresh()}catch(e){S.error=e.message;render()}}
async function toggleFolderPublic(id){const f=S.folders.find(x=>x.id===id);try{await api(`/api/drive/folders/${enc(id)}/public`,{method:"PATCH",body:JSON.stringify({isPublic:!f.isPublic})});S.error="";toast(!f.isPublic?"文件夹已公开":"文件夹已设为私密");await refresh()}catch(e){S.error=e.message;render()}}
function downloadFile(id){const f=S.files.find(x=>x.id===id);if(!f)return;const a=document.createElement("a");a.href=f.downloadUrl;a.download=f.name;a.style.display="none";document.body.appendChild(a);a.click();a.remove()}
async function writeClipboard(text){if(navigator.clipboard?.writeText&&window.isSecureContext){try{await navigator.clipboard.writeText(text);return}catch{}}const input=document.createElement("textarea");input.value=text;input.setAttribute("readonly","");input.style.position="fixed";input.style.opacity="0";document.body.appendChild(input);input.select();input.setSelectionRange(0,input.value.length);const copied=document.execCommand("copy");input.remove();if(!copied)throw new Error("复制失败，请重试")}
function buildShareLink(rawUrl,expectedPrefix){if(!rawUrl||typeof rawUrl!=="string")throw new Error("分享链接不可用，请刷新后重试");const resolved=new URL(rawUrl,location.origin);if(!resolved.pathname.startsWith(expectedPrefix))throw new Error("分享链接格式异常");return resolved.href}
async function shareFile(id){const key=`file:${id}`;if(S.sharePending.has(key))return;let f=S.files.find(x=>x.id===id);if(!f)return;S.sharePending.add(key);let changed=false;try{if(!f.isPublic||!f.publicUrl){f=await api(`/api/drive/files/${enc(id)}/public`,{method:"PATCH",body:JSON.stringify({isPublic:true})});const i=S.files.findIndex(x=>x.id===id);if(i>=0)S.files[i]=f;changed=true}const href=buildShareLink(f.publicUrl,"/public/");await writeClipboard(href);toast("直链已复制")}catch(e){toast(e.message||"复制失败",true)}finally{S.sharePending.delete(key);if(changed)await reloadDriveItems().catch(()=>{})}}
async function shareFilePage(id){const key=`file:${id}`;if(S.sharePending.has(key))return;let f=S.files.find(x=>x.id===id);if(!f)return;S.sharePending.add(key);let changed=false;try{if(!f.isPublic||!f.shareUrl){f=await api(`/api/drive/files/${enc(id)}/public`,{method:"PATCH",body:JSON.stringify({isPublic:true})});const i=S.files.findIndex(x=>x.id===id);if(i>=0)S.files[i]=f;changed=true}const href=buildShareLink(f.shareUrl,"/share/");await writeClipboard(href);toast("分享页链接已复制")}catch(e){toast(e.message||"复制失败",true)}finally{S.sharePending.delete(key);if(changed)await reloadDriveItems().catch(()=>{})}}
async function shareFolder(id){const key=`folder:${id}`;if(S.sharePending.has(key))return;let f=S.folders.find(x=>x.id===id);if(!f)return;S.sharePending.add(key);let changed=false;try{if(!f.isPublic||!f.shareUrl){f=await api(`/api/drive/folders/${enc(id)}/public`,{method:"PATCH",body:JSON.stringify({isPublic:true})});const i=S.folders.findIndex(x=>x.id===id);if(i>=0)S.folders[i]=f;changed=true}const href=buildShareLink(f.shareUrl,"/share/folder/");await writeClipboard(href);toast("文件夹分享链接已复制")}catch(e){toast(e.message||"复制失败",true)}finally{S.sharePending.delete(key);if(changed)await reloadDriveItems().catch(()=>{})}}
async function copyLink(id){const f=S.files.find(x=>x.id===id);if(!f)return;try{await writeClipboard(new URL(f.publicUrl||f.downloadUrl,location.origin).href);toast(f.publicUrl?"公开直链已复制":"私密下载地址已复制")}catch(e){toast(e.message||"复制失败",true)}}
function enqueueFiles(files,kind){const targetFolderId=kind==="imageHost"?S.imageFolder:S.folder,batch={policy:null};[...files].forEach(file=>{const t={id:crypto.randomUUID(),name:file.name,size:file.size,file,kind,targetFolderId,batch,progress:0,status:"queued",message:""};S.uploads.push(t);S.uploadQueue.push(t)});updateUploadDom();processNext()}
function enqueueDriveFiles(files){enqueueFiles(files,"drive")}
function enqueueImageFiles(files){enqueueFiles(files,"imageHost")}
async function processNext(){if(S.uploading)return;const t=S.uploadQueue.shift();if(!t)return;S.uploading=true;await uploadTask(t);S.uploading=false;processNext()}
function uploadConflictModalHtml(){const c=S.uploadConflict;if(!c)return"";return `<div class="modal-backdrop" id="uploadConflictBackdrop" onclick="if(event.target===this)resolveUploadConflict('cancel')"><div class="modal" role="dialog" aria-modal="true" aria-labelledby="uploadConflictTitle">${modalHeader("同名文件冲突","resolveUploadConflict('cancel')")}<p>目标文件夹中已存在「<b>${esc(c.name)}</b>」。请选择处理方式（不会覆盖原文件）：</p><label class="conflict-batch-opt"><input type="checkbox" id="uploadConflictApplyBatch"><span>对本批次后续同名冲突使用相同选择</span></label><div class="modal-actions"><button type="button" class="secondary" onclick="resolveUploadConflict('cancel')">取消</button><button type="button" class="secondary" onclick="resolveUploadConflict('skip')">跳过</button><button type="button" class="primary" onclick="resolveUploadConflict('rename')">自动重命名</button></div></div></div>`}
function askUploadConflict(name,kind){return new Promise(resolve=>{S.uploadConflict={name,kind,resolve};app.insertAdjacentHTML("beforeend",uploadConflictModalHtml())})}
function resolveUploadConflict(choice){const c=S.uploadConflict;if(!c)return;const applyBatch=Boolean($("uploadConflictApplyBatch")?.checked);S.uploadConflict=null;$("uploadConflictBackdrop")?.remove();c.resolve({choice,applyBatch})}
function sendUploadXhr(t,policy){return new Promise((res,rej)=>{const data=new FormData();data.append("folderId",t.targetFolderId);data.append("conflictPolicy",policy);data.append("file",t.file);const xhr=new XMLHttpRequest();xhr.upload.onprogress=e=>{if(e.lengthComputable){t.progress=Math.min(99,Math.round(e.loaded/e.total*100));updateUploadDom()}};xhr.onload=()=>{let body=null;try{body=xhr.responseText?JSON.parse(xhr.responseText):null}catch{}if(xhr.status>=200&&xhr.status<300)res(body);else{const err=new Error(body?.error||parseErr(xhr.responseText));err.status=xhr.status;rej(err)}};xhr.onerror=()=>rej(new Error("网络错误"));xhr.open("POST",t.kind==="imageHost"?"/api/image-host/upload":"/api/upload");const ct=getCsrfToken();if(ct)xhr.setRequestHeader("X-CSRF-Token",ct);xhr.send(data)})}
async function uploadTask(t){t.status="uploading";t.progress=0;updateUploadDom();try{let policy=t.batch?.policy||"cancel";let resp;try{resp=await sendUploadXhr(t,policy)}catch(err){if(err.status===409&&!t.batch?.policy){const ans=await askUploadConflict(t.name,t.kind);if(ans.applyBatch&&t.batch)t.batch.policy=ans.choice;if(ans.choice==="cancel"){t.status="cancelled";t.message="同名已取消";updateUploadDom();toast("已取消上传");return}if(ans.choice==="skip"){t.status="skipped";t.message="同名已跳过";updateUploadDom();toast("已跳过同名文件");return}t.progress=0;updateUploadDom();resp=await sendUploadXhr(t,"rename")}else if(err.status===409&&t.batch?.policy==="cancel"){t.status="cancelled";t.message="同名已取消";updateUploadDom();return}else{throw err}}if(resp?.skipped){t.status="skipped";t.message="同名已跳过";updateUploadDom();toast("已跳过同名文件");return}if(resp?.name)t.name=resp.name;t.progress=100;t.status="done";updateUploadDom();toast("上传完成");await refreshUploadedTarget(t)}catch(e){t.status="failed";t.message=e.message;updateUploadDom();toast(`上传失败：${e.message}`,true)}finally{delete t.file}}
function updateUploadDom(){const drive=$("driveUploads"),images=$("imageUploads");if(drive){const tasks=S.uploads.filter(t=>t.kind!=="imageHost");drive.innerHTML=tasks.map(taskHtml).join("");drive.hidden=!tasks.length}if(images){const tasks=S.uploads.filter(t=>t.kind==="imageHost");images.innerHTML=tasks.map(imageTaskHtml).join("");images.hidden=!tasks.length}}
function addDriveMobileActions(){document.querySelectorAll(".drive-folder-group>[data-item-id],.drive-file-group>[data-item-id]").forEach(row=>{const actions=row.querySelector(".actions");if(!actions||actions.querySelector(".mobile-drive-more-button"))return;const button=document.createElement("button");button.type="button";button.className="mobile-drive-more-button";button.title="更多操作";button.setAttribute("aria-label","更多操作");button.innerHTML=svgIcon("more");button.onclick=()=>openDriveMore(row.dataset.itemType,row.dataset.itemId);actions.appendChild(button)})}
function filterVisibleItems(){const query=S.search.trim().toLocaleLowerCase(),drive=S.view==="drive",selector=drive?".drive-folder-group>[data-item-id],.drive-file-group>[data-item-id]":".image-folder-group>[data-item-id],.image-file-group>[data-item-id]";if(drive)addDriveMobileActions();const nodes=[...document.querySelectorAll(selector)];let matches=0;for(const node of nodes){const label=node.querySelector(".name b,.image-info b,.image-list-name b,.image-folder-card>b"),visible=!query||Boolean(label?.textContent.toLocaleLowerCase().includes(query));node.hidden=!visible;if(visible)matches++}const contentEmpty=document.querySelector(drive?".drive-empty":".image-empty"),searchEmpty=document.querySelector(".search-empty");if(contentEmpty)contentEmpty.hidden=nodes.length>0||Boolean(query);if(searchEmpty)searchEmpty.hidden=!query||matches>0}
async function refreshUploadedTarget(t){if(t.kind==="drive"&&S.view==="drive"&&S.folder===t.targetFolderId)await reloadDriveItems();else if(t.kind==="imageHost"&&S.view==="imageHost"&&S.imageFolder===t.targetFolderId)await reloadImageItems()}
async function reloadDriveItems(){const [folders,files,stats]=await Promise.all([api("/api/drive/folders"),api(`/api/drive/files?folderId=${enc(S.folder)}`),api("/api/stats")]);S.folders=folders;S.files=files;S.stats=stats;S.driveSelected=new Set([...S.driveSelected].filter(key=>{const [type,id]=key.split(":");return type==="folder"?folders.some(f=>f.id===id&&f.parentId===S.folder):files.some(f=>f.id===id)}));const folderGroup=document.querySelector(".drive-folder-group"),fileGroup=document.querySelector(".drive-file-group"),empty=document.querySelector(".drive-empty");if(folderGroup)folderGroup.innerHTML=folders.filter(x=>x.parentId===S.folder).map(folderRow).join("");if(fileGroup)fileGroup.innerHTML=files.map(fileRow).join("");if(empty)empty.hidden=folders.some(x=>x.parentId===S.folder)||files.length;const driveSummary=`共 ${S.stats.totalFiles} 个文件 · ${fmtSize(S.stats.totalBytes)}`;const hMuted=document.querySelector(".work>header:not(.mobile-header) p.muted"),mSub=document.querySelector(".mobile-header .mobile-title small");if(hMuted)hMuted.textContent=driveSummary;if(mSub)mSub.textContent=driveSummary;filterVisibleItems();updateManagementBar("drive");initSortables("drive")}
async function reloadImageItems(){const [folders,files]=await Promise.all([api("/api/image-host/folders"),api(`/api/image-host/files?folderId=${enc(S.imageFolder)}`)]);S.imageFolders=folders;S.imageFiles=files;S.selectedImageIds=new Set([...S.selectedImageIds].filter(id=>files.some(f=>f.id===id)));S.selectedImageFolderIds=new Set([...S.selectedImageFolderIds].filter(id=>folders.some(f=>f.id===id&&f.parentId===S.imageFolder)));const folderGroup=document.querySelector(".image-folder-group"),fileGroup=document.querySelector(".image-file-group"),empty=document.querySelector(".image-empty"),renderer=S.imageViewMode==="list"?imageListRow:imageCard,currentFolders=folders.filter(x=>x.parentId===S.imageFolder);if(folderGroup)folderGroup.innerHTML=currentFolders.map(imageFolderCard).join("");if(fileGroup)fileGroup.innerHTML=files.map(renderer).join("");if(empty)empty.hidden=currentFolders.length||files.length;const imgSummary=`${files.length} 张图片`;const hMuted=document.querySelector(".work>header:not(.mobile-header) p.muted"),mSub=document.querySelector(".mobile-header .mobile-title small");if(hMuted)hMuted.textContent=imgSummary;if(mSub)mSub.textContent=imgSummary;filterVisibleItems();updateImageSelectionDom();initSortables("image_host")}
async function api(path,opt={}){const h=new Headers(opt.headers||{});if(opt.body&&typeof opt.body==="string")h.set("content-type","application/json");const m=String(opt.method||"GET").toUpperCase();if(m!=="GET"&&m!=="HEAD"&&!h.has("x-csrf-token")){const ct=getCsrfToken();if(ct)h.set("x-csrf-token",ct)}const r=await fetch(path,{...opt,headers:h});const tx=await r.text();const d=tx?JSON.parse(tx):null;if(!r.ok)throw new Error(d?.error||`请求失败 (${r.status})`);return d}
function imageCard(f){const selected=S.selectedImageIds.has(f.id),id=esc(f.id);return `<article class="image-card ${selected?"selected":""}" data-image-id="${id}" data-item-id="${id}" data-item-type="file"><button type="button" data-select-id="${id}" class="image-select ${selected?"selected":""}" onclick="event.stopPropagation();toggleImageSelection('${id}')" title="选择" aria-label="选择">${selected?"✓":""}</button><button type="button" class="drag-handle" title="拖动排序" aria-label="拖动排序">${svgIcon("grip")}</button><button type="button" class="image-thumb" onclick="previewImage('${id}')" title="预览"><img src="${esc(f.publicUrl)}" alt="${esc(f.name)}" loading="lazy"></button><div class="image-info"><b title="${esc(f.name)}">${esc(f.name)}</b><small>${fmtSize(f.size)} · ${fmtDate(f.updatedAt)}</small></div><div class="image-actions mobile-primary-actions"><button type="button" class="secondary" onclick="previewImage('${id}')">${svgIcon("eye")}<span>预览</span></button><button type="button" class="secondary share-tint" onclick="copyImageFormat('${id}','direct')">${svgIcon("link")}<span>复制直链</span></button><button type="button" class="secondary mobile-more-button" onclick="openImageMore('${id}')">更多</button><button type="button" class="secondary share-tint mobile-hidden-action" onclick="copyImageFormat('${id}','markdown')">复制 Markdown</button><button type="button" class="secondary share-tint mobile-hidden-action" onclick="copyImageFormat('${id}','html')">复制 HTML</button><button type="button" class="secondary mobile-hidden-action" onclick="openMove('image_host',[{type:'file',id:'${id}'}])">${svgIcon("move")}<span>移动</span></button><button type="button" class="secondary reorder-button" onclick="moveOrder('image_host','file','${id}',-1)" title="上移" aria-label="上移">${svgIcon("up")}</button><button type="button" class="secondary reorder-button" onclick="moveOrder('image_host','file','${id}',1)" title="下移" aria-label="下移">${svgIcon("down")}</button><button type="button" class="secondary danger-action mobile-hidden-action" onclick="openImageDelete('${id}')">${svgIcon("delete")}<span>删除</span></button></div></article>`}
function imageListRow(f){const selected=S.selectedImageIds.has(f.id),id=esc(f.id);return `<article class="image-list-row ${selected?"selected":""}" data-image-id="${id}" data-item-id="${id}" data-item-type="file"><button type="button" data-select-id="${id}" class="image-select image-list-select ${selected?"selected":""}" onclick="toggleImageSelection('${id}')" title="选择" aria-label="选择">${selected?"✓":""}</button><button type="button" class="drag-handle" title="拖动排序" aria-label="拖动排序">${svgIcon("grip")}</button><img src="${esc(f.publicUrl)}" alt="${esc(f.name)}" loading="lazy" onclick="previewImage('${id}')"><div class="image-list-name"><b title="${esc(f.name)}">${esc(f.name)}</b><small class="image-list-meta">${esc(f.contentType||"图片")}</small></div><span class="image-list-size">${fmtSize(f.size)}</span><span class="image-list-date">${fmtDate(f.updatedAt)}</span><div class="image-list-actions mobile-primary-actions"><button type="button" class="secondary" onclick="previewImage('${id}')">预览</button><button type="button" class="secondary share-tint" onclick="copyImageFormat('${id}','direct')">直链</button><button type="button" class="secondary mobile-more-button" onclick="openImageMore('${id}')">更多</button><button type="button" class="secondary share-tint mobile-hidden-action" onclick="copyImageFormat('${id}','markdown')">Markdown</button><button type="button" class="secondary share-tint mobile-hidden-action" onclick="copyImageFormat('${id}','html')">HTML</button><button type="button" class="secondary mobile-hidden-action" onclick="openMove('image_host',[{type:'file',id:'${id}'}])">移动</button><button type="button" class="secondary reorder-button" onclick="moveOrder('image_host','file','${id}',-1)" title="上移" aria-label="上移">${svgIcon("up")}</button><button type="button" class="secondary reorder-button" onclick="moveOrder('image_host','file','${id}',1)" title="下移" aria-label="下移">${svgIcon("down")}</button><button type="button" class="secondary danger-action mobile-hidden-action" onclick="openImageDelete('${id}')">删除</button></div></article>`}
function imageFolderCard(f){const selected=S.selectedImageFolderIds.has(f.id),id=esc(f.id);return `<article class="image-folder-card ${selected?"selected":""}" data-item-id="${id}" data-item-type="folder" onclick="enterImageFolder('${id}')"><button type="button" class="item-select ${selected?"selected":""}" onclick="event.stopPropagation();toggleImageFolderSelection('${id}')" title="选择" aria-label="选择">${selected?"✓":""}</button><button type="button" class="drag-handle" onclick="event.stopPropagation()" title="拖动排序" aria-label="拖动排序">${svgIcon("grip")}</button><div class="image-folder-ico" aria-hidden="true">${svgIcon("drive")}</div><b title="${esc(f.name)}">${esc(f.name)}</b><small>${f.imageCount||0} 张图片</small><div class="image-actions"><button type="button" class="secondary" onclick="event.stopPropagation();openMove('image_host',[{type:'folder',id:'${id}'}])">${svgIcon("move")}<span>移动</span></button><button type="button" class="secondary reorder-button" onclick="event.stopPropagation();moveOrder('image_host','folder','${id}',-1)" title="上移" aria-label="上移">${svgIcon("up")}</button><button type="button" class="secondary reorder-button" onclick="event.stopPropagation();moveOrder('image_host','folder','${id}',1)" title="下移" aria-label="下移">${svgIcon("down")}</button><button type="button" class="secondary" onclick="event.stopPropagation();openImageFolderRename('${id}')">${svgIcon("rename")}<span>重命名</span></button><button type="button" class="secondary danger-action" onclick="event.stopPropagation();openImageFolderDelete('${id}')">${svgIcon("delete")}<span>删除</span></button></div></article>`}
function imagePreviewModal(){const f=S.imageFiles.find(x=>x.id===S.imagePreview);if(!f)return"";return `<div class="modal-backdrop image-preview-backdrop" onclick="if(event.target===this)closeImagePreview()"><div class="image-preview-modal"><button type="button" class="icon image-close" onclick="closeImagePreview()" title="关闭" aria-label="关闭">${svgIcon("x")}</button><img src="${esc(f.publicUrl)}" alt="${esc(f.name)}"><p>${esc(f.name)}</p></div></div>`}
function imageDeleteModal(){const f=S.imageFiles.find(x=>x.id===S.imageDeleteModal);if(!f)return"";return `<div class="modal-backdrop" onclick="if(event.target===this)closeImageDelete()"><div class="modal">${modalHeader("删除图片？","closeImageDelete()")}<p>${esc(f.name)}</p><div class="modal-actions"><button type="button" class="secondary" onclick="closeImageDelete()">取消</button><button type="button" class="primary danger-primary" onclick="confirmImageDelete()">删除</button></div></div></div>`}
function bindImageModal(){document.onkeydown=e=>{if(e.key!=="Escape")return;if(document.querySelector(".mobile-drawer.open")){closeDrawer();return}if(S.uploadConflict)resolveUploadConflict("cancel");else if(S.imagePreview)closeImagePreview();else if(S.imageDeleteModal)closeImageDelete();else if(S.imageBatchDeleteModal)closeBatchDelete();else if(S.moveModal)closeMove();else if(S.imageMoreModal)closeImageMore();else if(S.imageFolderModal)closeImageFolderModal();else if(S.imageFolderDeleteModal)closeImageFolderDelete()};if(S.imageFolderModal){const form=$("imageFolderForm");if(form)form.onsubmit=submitImageFolderModal}}
function previewImage(id){S.imagePreview=id;renderPreservingScroll()}
function closeImagePreview(){S.imagePreview=null;renderPreservingScroll()}
function openImageDelete(id){S.imageDeleteModal=id;renderPreservingScroll()}
function closeImageDelete(){S.imageDeleteModal=null;renderPreservingScroll()}
function openImageMore(id){S.imageMoreModal=id;renderPreservingScroll()}
function closeImageMore(){S.imageMoreModal=null;renderPreservingScroll()}
function imageMoreSheet(){const f=S.imageFiles.find(x=>x.id===S.imageMoreModal);if(!f)return"";const id=esc(f.id);return `<div class="image-more-sheet open" onclick="if(event.target===this)closeImageMore()"><div class="image-more-panel"><h3>${esc(f.name)}</h3><button type="button" class="sheet-share" onclick="copyImageFormat('${id}','markdown');closeImageMore()">${svgIcon("sharePage")}<span>复制 Markdown</span></button><button type="button" class="sheet-share" onclick="copyImageFormat('${id}','html');closeImageMore()">${svgIcon("code")}<span>复制 HTML</span></button><button type="button" onclick="closeImageMore();openImageMove(['${id}'])">${svgIcon("move")}<span>移动</span></button><button type="button" class="danger-action" onclick="closeImageMore();openImageDelete('${id}')">${svgIcon("delete")}<span>删除</span></button><button type="button" onclick="closeImageMore()">取消</button></div></div>`}
function openDriveMore(type,id){const item=type==="folder"?S.folders.find(x=>x.id===id):S.files.find(x=>x.id===id);if(!item)return;closeDriveMore();S.driveMoreModal={type,id};app.insertAdjacentHTML("beforeend",driveMoreSheet())}
function closeDriveMore(){S.driveMoreModal=null;document.querySelector(".drive-more-sheet")?.remove()}
function driveMoreSheet(){const m=S.driveMoreModal;if(!m)return"";const item=m.type==="folder"?S.folders.find(x=>x.id===m.id):S.files.find(x=>x.id===m.id);if(!item)return"";const id=esc(item.id),actions=m.type==="folder"?`<button type="button" class="sheet-share" onclick="closeDriveMore();shareFolder('${id}')">${svgIcon("shareFolder")}<span>复制文件夹分享链接</span></button><button type="button" onclick="closeDriveMore();openMove('drive',[{type:'folder',id:'${id}'}])">${svgIcon("move")}<span>移动</span></button><button type="button" onclick="closeDriveMore();renameFolder('${id}')">${svgIcon("rename")}<span>重命名</span></button><button type="button" class="danger-action" onclick="closeDriveMore();deleteFolder('${id}')">${svgIcon("delete")}<span>删除</span></button>`:`<button type="button" class="sheet-share" onclick="closeDriveMore();downloadFile('${id}')">${svgIcon("download")}<span>下载</span></button><button type="button" class="sheet-share" onclick="closeDriveMore();shareFile('${id}')">${svgIcon("link")}<span>复制直链</span></button><button type="button" class="sheet-share" onclick="closeDriveMore();shareFilePage('${id}')">${svgIcon("sharePage")}<span>复制分享页链接</span></button><button type="button" onclick="closeDriveMore();setDownloadLimit('${id}')">${svgIcon("disc")}<span>设置流量限制</span></button><button type="button" onclick="closeDriveMore();openMove('drive',[{type:'file',id:'${id}'}])">${svgIcon("move")}<span>移动</span></button><button type="button" onclick="closeDriveMore();renameFile('${id}')">${svgIcon("rename")}<span>重命名</span></button><button type="button" class="danger-action" onclick="closeDriveMore();deleteFile('${id}')">${svgIcon("delete")}<span>删除</span></button>`;return `<div class="image-more-sheet drive-more-sheet open" onclick="if(event.target===this)closeDriveMore()"><div class="image-more-panel"><h3>${esc(item.name)}</h3>${actions}<button type="button" onclick="closeDriveMore()">取消</button></div></div>`}
async function confirmImageDelete(){const id=S.imageDeleteModal;if(!id)return;const btn=document.querySelector(".modal .danger-primary");if(btn){if(btn.disabled)return;btn.disabled=true}try{await api(`/api/image-host/files/${enc(id)}`,{method:"DELETE"});S.imageDeleteModal=null;toast("图片已删除");await refreshImageHost()}catch(e){S.imageDeleteModal=null;toast("删除失败",true)}}
async function copyImageFormat(id,format){const f=S.imageFiles.find(x=>x.id===id);if(!f)return;const url=new URL(f.publicUrl,location.origin).href;const text=format==="direct"?url:format==="markdown"?`![${f.name}](${url})`:`<img src="${url}" alt="${f.name}">`;try{await writeClipboard(text);toast(format==="direct"?"直链已复制":format==="markdown"?"Markdown 已复制":"HTML 已复制")}catch(e){toast(e.message||"复制失败",true)}}
function imageScrollTop(){const work=document.querySelector(".work"),mobile=matchMedia("(max-width:920px)").matches;return !mobile&&work?work.scrollTop:(document.scrollingElement?.scrollTop||window.scrollY)}
function restoreImageScroll(scroll){const work=document.querySelector(".work"),mobile=matchMedia("(max-width:920px)").matches;if(!mobile&&work)work.scrollTop=scroll;else window.scrollTo(0,scroll)}
function renderPreservingScroll(){const scroll=imageScrollTop();render();restoreImageScroll(scroll);requestAnimationFrame(()=>restoreImageScroll(scroll))}
function focusWithoutScroll(id){requestAnimationFrame(()=>$(id)?.focus({preventScroll:true}))}
function updateImageSelectionDom(){const visible=S.imageFiles.filter(x=>x.name.toLowerCase().includes(S.search.toLowerCase()));document.querySelectorAll("[data-image-id]").forEach(row=>{const id=row.dataset.imageId,selected=S.selectedImageIds.has(id);row.classList.toggle("selected",selected);const control=row.querySelector("[data-select-id]");if(control){control.classList.toggle("selected",selected);control.textContent=selected?"✓":""}});document.querySelectorAll('[data-item-type="folder"]').forEach(row=>{const selected=S.selectedImageFolderIds.has(row.dataset.itemId);row.classList.toggle("selected",selected);const control=row.querySelector(".item-select");if(control){control.classList.toggle("selected",selected);control.textContent=selected?"✓":""}});const all=visible.length>0&&visible.every(f=>S.selectedImageIds.has(f.id)),selectAll=$("imageSelectAll");if(selectAll)selectAll.textContent=all?"取消全选":"全选";updateManagementBar("image_host")}
function setImageViewMode(mode){S.imageViewMode=mode==="list"?"list":"grid";localStorage.setItem("r2_image_view_mode",S.imageViewMode);const scroll=imageScrollTop();render();requestAnimationFrame(()=>restoreImageScroll(scroll))}
function toggleImageSelection(id){if(S.selectedImageIds.has(id))S.selectedImageIds.delete(id);else S.selectedImageIds.add(id);updateImageSelectionDom()}
function toggleImageFolderSelection(id){if(S.selectedImageFolderIds.has(id))S.selectedImageFolderIds.delete(id);else S.selectedImageFolderIds.add(id);updateImageSelectionDom()}
function toggleSelectAll(){const files=S.imageFiles.filter(x=>x.name.toLowerCase().includes(S.search.toLowerCase()));const all=files.length>0&&files.every(f=>S.selectedImageIds.has(f.id));files.forEach(f=>all?S.selectedImageIds.delete(f.id):S.selectedImageIds.add(f.id));updateImageSelectionDom()}
function clearImageSelection(){S.selectedImageIds.clear();S.selectedImageFolderIds.clear();updateImageSelectionDom()}
function enterImageFolder(id){S.imageFolder=id;S.search="";clearAllSelections();refreshImageHost()}
function imageCrumbs(){const arr=[{id:"root",name:"我的图床"}];let c=S.imageFolder,chain=[];while(c!=="root"){const f=S.imageFolders.find(x=>x.id===c);if(!f)break;chain.unshift(f);c=f.parentId}arr.push(...chain);return arr.map(x=>`<button onclick="S.imageFolder='${esc(x.id)}';S.search='';clearAllSelections();refreshImageHost()">${esc(x.name)}</button>`).join("<span>/</span>")}
function openImageFolderCreate(){S.imageFolderModal={mode:"create",id:null,name:""};renderPreservingScroll();focusWithoutScroll("imageFolderName")}
function openImageFolderRename(id){const f=S.imageFolders.find(x=>x.id===id);if(f){S.imageFolderModal={mode:"rename",id,name:f.name};renderPreservingScroll();focusWithoutScroll("imageFolderName")}}
function closeImageFolderModal(){S.imageFolderModal=null;renderPreservingScroll()}
async function submitImageFolderModal(e){e.preventDefault();const m=S.imageFolderModal;if(!m)return;const btn=e.target.querySelector("button.primary");if(btn){if(btn.disabled)return;btn.disabled=true}const name=String($("imageFolderName").value||"").trim();if(!name){if(btn)btn.disabled=false;return}try{if(m.mode==="create"){await api("/api/image-host/folders",{method:"POST",body:JSON.stringify({name,parentId:S.imageFolder})});toast("文件夹已创建")}else{await api(`/api/image-host/folders/${enc(m.id)}`,{method:"PATCH",body:JSON.stringify({name})});toast("文件夹已重命名")}S.imageFolderModal=null;await refreshImageHost()}catch(err){S.imageFolderModal={...m,name,error:err.message};renderPreservingScroll();focusWithoutScroll("imageFolderName")}}
function imageFolderModal(){const m=S.imageFolderModal;if(!m)return"";return `<div class="modal-backdrop" onclick="if(event.target===this)closeImageFolderModal()"><form class="modal" id="imageFolderForm">${modalHeader(m.mode==="create"?"新建图床文件夹":"重命名图床文件夹","closeImageFolderModal()")}${m.error?`<div class="modal-err" role="alert">${esc(m.error)}</div>`:""}<label><span>文件夹名称</span><input id="imageFolderName" maxlength="80" value="${esc(m.name)}" required></label><div class="modal-actions"><button type="button" class="secondary" onclick="closeImageFolderModal()">取消</button><button class="primary">${m.mode==="create"?"创建":"保存"}</button></div></form></div>`}
function openImageFolderDelete(id){S.imageFolderDeleteModal=id;renderPreservingScroll()}
function closeImageFolderDelete(){S.imageFolderDeleteModal=null;renderPreservingScroll()}
function imageFolderDeleteModal(){const f=S.imageFolders.find(x=>x.id===S.imageFolderDeleteModal);if(!f)return"";return `<div class="modal-backdrop" onclick="if(event.target===this)closeImageFolderDelete()"><div class="modal">${modalHeader("删除文件夹？","closeImageFolderDelete()")}<p>${esc(f.name)}</p><div class="modal-actions"><button type="button" class="secondary" onclick="closeImageFolderDelete()">取消</button><button type="button" class="primary danger-primary" onclick="confirmImageFolderDelete()">删除</button></div></div></div>`}
async function confirmImageFolderDelete(){const id=S.imageFolderDeleteModal;if(!id)return;const btn=document.querySelector(".modal .danger-primary");if(btn){if(btn.disabled)return;btn.disabled=true}try{await api(`/api/image-host/folders/${enc(id)}`,{method:"DELETE"});S.imageFolderDeleteModal=null;toast("文件夹已删除");await refreshImageHost()}catch(e){if(btn)btn.disabled=false;toast(e.message,true)}}
function openBatchDelete(){if(S.selectedImageIds.size){S.imageBatchDeleteModal=true;renderPreservingScroll()}}
function closeBatchDelete(){S.imageBatchDeleteModal=false;renderPreservingScroll()}
function batchDeleteModal(){if(!S.imageBatchDeleteModal)return"";return `<div class="modal-backdrop" onclick="if(event.target===this)closeBatchDelete()"><div class="modal">${modalHeader(`确认删除选中的 ${S.selectedImageIds.size} 张图片？`,"closeBatchDelete()")}<p>删除后无法恢复。</p><div class="modal-actions"><button type="button" class="secondary" onclick="closeBatchDelete()">取消</button><button type="button" class="primary danger-primary" onclick="confirmBatchDelete()">删除</button></div></div></div>`}
async function confirmBatchDelete(){const ids=[...S.selectedImageIds];if(!ids.length)return;const btn=document.querySelector(".modal .danger-primary");if(btn){if(btn.disabled)return;btn.disabled=true}try{const result=await api("/api/image-host/files/batch-delete",{method:"POST",body:JSON.stringify({ids})});S.selectedImageIds.clear();S.imageBatchDeleteModal=false;toast(result.failed?.length?`已删除 ${result.deleted.length} 项，${result.failed.length} 项失败`:"图片已删除");await refreshImageHost()}catch(e){if(btn)btn.disabled=false;toast("删除失败",true)}}
function openImageMove(ids){const items=[...new Set((ids||[]).filter(Boolean))].map(id=>({type:"file",id}));openMove("image_host",items)}
function closeImageMove(){closeMove()}
function selectedItems(category){if(category==="drive")return [...S.driveSelected].map(key=>{const [type,...parts]=key.split(":");return{type,id:parts.join(":")}});return[...S.selectedImageFolderIds].map(id=>({type:"folder",id})).concat([...S.selectedImageIds].map(id=>({type:"file",id})))}
function managementBar(category){const items=selectedItems(category),canDelete=category==="image_host"&&items.length&&items.every(x=>x.type==="file"),id=category==="image_host"?"imageSelectionBar":"managementBar";return `<section class="management-bar" id="${id}" ${items.length?"":"hidden"}><span class="selection-count">已选择 ${items.length} 项</span><span class="spacer"></span><button type="button" class="secondary" onclick="clearAllSelections();updateManagementBar('${category}')">取消选择</button><button type="button" class="primary" onclick="openMove('${category}',selectedItems('${category}'))">移动到</button>${category==="image_host"?`<button type="button" id="imageBatchDeleteButton" class="primary danger-primary" ${canDelete?"":"hidden"} onclick="openBatchDelete()">删除</button>`:""}</section>`}
function updateManagementBar(category){const bar=$(category==="image_host"?"imageSelectionBar":"managementBar");if(!bar)return;const items=selectedItems(category),count=bar.querySelector(".selection-count"),deleteButton=$("imageBatchDeleteButton");bar.hidden=!items.length;if(count)count.textContent=`已选择 ${items.length} 项`;if(deleteButton)deleteButton.hidden=!(items.length&&items.every(x=>x.type==="file"))}
function clearAllSelections(){S.driveSelected.clear();S.selectedImageIds.clear();S.selectedImageFolderIds.clear();document.querySelectorAll(".selected").forEach(node=>node.classList.remove("selected"));document.querySelectorAll(".item-select,.image-select").forEach(node=>node.textContent="")}
function toggleDriveSelection(type,id){const key=`${type}:${id}`;if(S.driveSelected.has(key))S.driveSelected.delete(key);else S.driveSelected.add(key);const row=document.querySelector(`[data-item-type="${type}"][data-item-id="${CSS.escape(id)}"]`);if(row){const selected=S.driveSelected.has(key);row.classList.toggle("selected",selected);const button=row.querySelector(".item-select");if(button){button.classList.toggle("selected",selected);button.textContent=selected?"✓":""}}updateManagementBar("drive")}
function openMove(category,items){const unique=[],seen=new Set();for(const item of items||[]){const key=`${item.type}:${item.id}`;if((item.type==="folder"||item.type==="file")&&item.id&&!seen.has(key)){seen.add(key);unique.push({type:item.type,id:item.id})}}if(!unique.length)return;S.moveModal={category,items:unique,folderId:category==="drive"?S.folder:S.imageFolder,conflictPolicy:"cancel"};renderPreservingScroll()}
function closeMove(){S.moveModal=null;renderPreservingScroll()}
function setMoveFolder(id){if(!S.moveModal)return;S.moveModal.folderId=id;renderPreservingScroll()}
function moveFolderList(){return S.moveModal?.category==="drive"?S.folders:S.imageFolders}
function moveCrumbs(folderId){const folders=moveFolderList(),rootName=S.moveModal?.category==="drive"?"我的网盘":"我的图床",arr=[{id:"root",name:rootName}];let current=folderId,chain=[];while(current!=="root"){const folder=folders.find(x=>x.id===current);if(!folder)break;chain.unshift(folder);current=folder.parentId}arr.push(...chain);return arr.map((x,i)=>`${i?"<span>/</span>":""}<button type="button" onclick="setMoveFolder('${esc(x.id)}')">${esc(x.name)}</button>`).join("")}
function folderUnderAnySelected(id){const folders=moveFolderList(),selected=new Set((S.moveModal?.items||[]).filter(x=>x.type==="folder").map(x=>x.id));let current=id,seen=new Set();while(current!=="root"&&!seen.has(current)){if(selected.has(current))return true;seen.add(current);current=folders.find(x=>x.id===current)?.parentId||"root"}return false}
function moveModalHtml(){const modal=S.moveModal;if(!modal)return"";const folders=moveFolderList().filter(x=>x.parentId===modal.folderId&&!folderUnderAnySelected(x.id));return `<div class="modal-backdrop" id="moveBackdrop" onclick="if(event.target===this)closeMove()"><div class="modal move-modal">${modalHeader("移动项目","closeMove()")}<p>选择 ${modal.items.length} 项的目标目录</p><div class="move-crumbs">${moveCrumbs(modal.folderId)}</div><div class="move-folders">${folders.map(f=>`<button type="button" class="move-folder" onclick="setMoveFolder('${esc(f.id)}')"><span class="ico ico-folder" style="width:26px;height:26px;border-radius:6px">${svgIcon("drive")}</span><span>${esc(f.name)}</span></button>`).join("")||`<div class="image-move-empty">这里没有可用的子文件夹</div>`}</div><label class="conflict-choice"><span>同名冲突</span><select id="conflictPolicy" onchange="S.moveModal.conflictPolicy=this.value"><option value="cancel" ${modal.conflictPolicy==="cancel"?"selected":""}>取消整个操作</option><option value="rename" ${modal.conflictPolicy==="rename"?"selected":""}>自动重命名</option><option value="skip" ${modal.conflictPolicy==="skip"?"selected":""}>跳过冲突项</option></select></label><div class="modal-actions"><button type="button" class="secondary" onclick="closeMove()">取消</button><button type="button" class="primary" onclick="confirmMove()">移动到此文件夹</button></div></div></div>`}
function moveReason(reason){return({not_found:"源项目不存在",cycle:"目标位于所选文件夹内部",name_conflict:"目标存在同名项目",covered_by_parent:"已随父文件夹移动",same_folder:"已经位于目标目录"})[reason]||reason||"未知原因"}
async function confirmMove(){const modal=S.moveModal;if(!modal)return;const button=document.querySelector(".move-modal .primary");if(button)button.disabled=true;try{const result=await api("/api/items/move",{method:"POST",body:JSON.stringify({category:modal.category,items:modal.items,folderId:modal.folderId,conflictPolicy:modal.conflictPolicy})});S.moveModal=null;clearAllSelections();$("moveBackdrop")?.remove();if(modal.category==="drive")await reloadDriveItems();else await reloadImageItems();const moved=result.moved?.length||0,skipped=result.skipped?.length||0,failed=result.failed?.length||0,detail=failed?moveReason(result.failed[0]?.reason):skipped?moveReason(result.skipped[0]?.reason):"";toast(`移动完成：成功 ${moved}，跳过 ${skipped}，失败 ${failed}${detail?`；${detail}`:""}`)}catch(e){if(button)button.disabled=false;toast(e.message||"移动失败")}}
function destroySortables(){for(const sortable of S.sortables||[])sortable.destroy();S.sortables=[]}
function initSortables(category){destroySortables();if(typeof Sortable==="undefined"||matchMedia("(max-width:920px)").matches||S.search.trim())return;const selector=category==="drive"?[".drive-folder-group",".drive-file-group"]:[".image-folder-group",".image-file-group"];for(const value of selector){const node=document.querySelector(value);if(!node||node.children.length<2)continue;const itemType=node.dataset.sortType;S.sortables.push(new Sortable(node,{animation:150,handle:".drag-handle",draggable:"[data-item-id]",ghostClass:"sortable-ghost",chosenClass:"sortable-chosen",onEnd:event=>{if(event.oldIndex===event.newIndex)return;persistOrder(category,itemType,[...node.querySelectorAll(":scope > [data-item-id]")].map(item=>item.dataset.itemId))}}))}}
function persistOrder(category,itemType,ids){const parentId=category==="drive"?S.folder:S.imageFolder,run=async()=>{try{await api("/api/items/reorder",{method:"POST",body:JSON.stringify({category,itemType,parentId,ids})});if(category==="drive")await reloadDriveItems();else await reloadImageItems();toast("顺序已保存")}catch(e){toast(e.message||"排序失败");if(category==="drive")await reloadDriveItems();else await reloadImageItems()}};S.sortPending=S.sortPending.then(run,run);return S.sortPending}
async function moveOrder(category,itemType,id,delta){if(S.search.trim())return toast("搜索结果中不能调整顺序");await S.sortPending;const parentId=category==="drive"?S.folder:S.imageFolder,folders=category==="drive"?S.folders:S.imageFolders,files=category==="drive"?S.files:S.imageFiles,items=itemType==="folder"?folders.filter(x=>x.parentId===parentId):files,ids=items.map(x=>x.id),index=ids.indexOf(id),next=index+delta;if(index<0||next<0||next>=ids.length)return toast(delta<0?"已经在最上方":"已经在最下方");[ids[index],ids[next]]=[ids[next],ids[index]];await persistOrder(category,itemType,ids)}
function crumbs(){const arr=[{id:"root",name:"我的网盘"}];let c=S.folder, chain=[];while(c!=="root"){const f=S.folders.find(x=>x.id===c);if(!f)break;chain.unshift(f);c=f.parentId}arr.push(...chain);return arr.map(x=>`<button onclick="S.folder='${esc(x.id)}';S.search='';clearAllSelections();refresh()">${esc(x.name)}</button>`).join("<span>/</span>")}
function parentOf(id){return S.folders.find(x=>x.id===id)?.parentId||"root"}
function parentRow(){return `<article class="row"><button type="button" class="name" onclick="S.folder='${esc(parentOf(S.folder))}';S.search='';clearAllSelections();refresh()"><span class="ico ico-parent">${svgIcon("parent")}</span><span><b>返回上级目录</b><small>上级文件夹</small></span></button><span class="count-cell"></span><span class="traffic-cell"></span><span class="limit-cell"></span><span class="size-cell">-</span><span class="privacy-cell">-</span><span class="updated-cell">-</span><span class="actions"></span></article>`}
function folderRow(f){const key=`folder:${f.id}`,selected=S.driveSelected.has(key),id=esc(f.id);return `<article class="row ${selected?"selected":""}" data-item-id="${id}" data-item-type="folder"><span class="item-name-cell"><button type="button" class="item-select ${selected?"selected":""}" onclick="toggleDriveSelection('folder','${id}')" title="选择" aria-label="选择">${selected?"✓":""}</button><button type="button" class="drag-handle" title="拖动排序" aria-label="拖动排序">${svgIcon("grip")}</button><button type="button" class="name" onclick="S.folder='${id}';S.search='';clearAllSelections();refresh()"><span class="ico ico-folder">${svgIcon("drive")}</span><span><b title="${esc(f.name)}">${esc(f.name)}</b><small>文件夹</small></span></button></span><span class="count-cell"></span><span class="traffic-cell"></span><span class="limit-cell"></span><span class="size-cell">-</span><span class="privacy-cell"><button type="button" class="privacy ${f.isPublic?"public":"private"}" onclick="toggleFolderPublic('${id}')">${f.isPublic?"公开":"私密"}</button></span><span class="updated-cell">${f.updatedAt?fmtDate(f.updatedAt):"-"}</span><span class="actions folder-actions"><span class="action-group action-group-org" role="group" aria-label="目录组织">${actionBtn("move","移动",`openMove('drive',[{type:'folder',id:'${id}'}])`,"mobile-action-keep","移动")}${actionBtn("up","上移",`moveOrder('drive','folder','${id}',-1)`,"reorder-button action-compact")}${actionBtn("down","下移",`moveOrder('drive','folder','${id}',1)`,"reorder-button action-compact")}</span><span class="action-group action-group-share" role="group" aria-label="分享">${actionBtn("shareFolder","分享",`shareFolder('${id}')`,"","分享")}</span><span class="action-group action-group-edit" role="group" aria-label="编辑">${actionBtn("rename","重命名",`renameFolder('${id}')`,"","重命名")}</span><span class="action-group action-group-danger" role="group" aria-label="危险操作">${actionBtn("delete","删除",`deleteFolder('${id}')`,"","删除")}</span></span></article>`}
function fileRow(f){const key=`file:${f.id}`,selected=S.driveSelected.has(key),id=esc(f.id),meta=fileVisualMeta(f.name,f.contentType);return `<article class="row ${selected?"selected":""}" data-item-id="${id}" data-item-type="file"><span class="item-name-cell"><button type="button" class="item-select ${selected?"selected":""}" onclick="toggleDriveSelection('file','${id}')" title="选择" aria-label="选择">${selected?"✓":""}</button><button type="button" class="drag-handle" title="拖动排序" aria-label="拖动排序">${svgIcon("grip")}</button><button type="button" class="name" onclick="downloadFile('${id}')"><span class="ico ${meta.cls}">${svgIcon(meta.icon)}</span><span><b title="${esc(f.name)}">${esc(f.name)}</b><small title="${esc(f.contentType)}">${esc(f.contentType)}</small></span></button></span><span class="count-cell">${f.downloadCount||0}</span><span class="traffic-cell">${fmtSize(f.downloadBytes||0)}</span><span class="limit-cell"><button type="button" class="limit-btn" onclick="setDownloadLimit('${id}')" title="设置流量限制">${fmtLimit(f.downloadLimitBytes)}</button></span><span class="size-cell">${fmtSize(f.size)}</span><span class="privacy-cell"><button type="button" class="privacy ${f.isPublic?"public":"private"}" onclick="togglePublic('${id}')">${f.isPublic?"公开":"私密"}</button></span><span class="updated-cell">${fmtDate(f.updatedAt)}</span><span class="actions file-actions"><span class="action-group action-group-org" role="group" aria-label="文件组织">${actionBtn("move","移动",`openMove('drive',[{type:'file',id:'${id}'}])`,"mobile-action-keep action-compact")}${actionBtn("up","上移",`moveOrder('drive','file','${id}',-1)`,"reorder-button action-compact")}${actionBtn("down","下移",`moveOrder('drive','file','${id}',1)`,"reorder-button action-compact")}</span><span class="action-group action-group-share" role="group" aria-label="分享与下载">${actionBtn("download","下载",`downloadFile('${id}')`,"action-compact")}${actionBtn("link","分享直链",`shareFile('${id}')`,"","直链")}${actionBtn("sharePage","分享页",`shareFilePage('${id}')`,"","分享页")}</span><span class="action-group action-group-edit" role="group" aria-label="编辑">${actionBtn("rename","重命名",`renameFile('${id}')`,"action-compact")}</span><span class="action-group action-group-danger" role="group" aria-label="危险操作">${actionBtn("delete","删除",`deleteFile('${id}')`,"action-compact")}</span></span></article>`}
function limitModal(){if(!S.limitModal)return"";const f=S.files.find(x=>x.id===S.limitModal.id),u=S.limitModal.unit||"GB";return `<div class="modal-backdrop" onclick="if(event.target===this)closeDownloadLimit()"><form class="modal" id="limitForm">${modalHeader("设置下载流量限制","closeDownloadLimit()")}<p>${esc(f?.name||"")}</p><label><span>最大下载流量（留空为不限）</span><span class="limit-field"><input id="limitInput" type="number" min="0" step="any" placeholder="不限" value="${esc(S.limitModal.value)}"><select id="limitUnit" aria-label="流量单位"><option value="GB" ${u==="GB"?"selected":""}>GB</option><option value="MB" ${u==="MB"?"selected":""}>MB</option><option value="KB" ${u==="KB"?"selected":""}>KB</option><option value="B" ${u==="B"?"selected":""}>B</option></select></span><small class="limit-hint">已用流量：${fmtSize(f?.downloadBytes||0)} · 设为 0 将禁止继续下载</small></label><div class="modal-actions"><button type="button" class="secondary" onclick="closeDownloadLimit()">取消</button><button class="primary">确定</button></div></form></div>`}
function taskHtml(t){const status=t.status==="failed"?esc(t.message||"上传失败"):t.status==="skipped"?"同名已跳过":t.status==="cancelled"?"已取消":t.status==="queued"?"排队中":t.status==="done"?"上传完成":`上传中 ${t.progress}%`;return `<article class="task"><div class="task-head"><span class="task-name">${svgIcon(t.status==="done"?"check":t.status==="failed"?"x":"uploadCloud")}<b title="${esc(t.name)}">${esc(t.name)}</b></span><span class="task-status ${t.status}">${status}</span></div>${t.status==="uploading"?`<div class="bar"><i style="width:${t.progress}%"></i></div>`:""}</article>`}
function imageTaskHtml(t){const status=t.status==="failed"?"上传失败":t.status==="skipped"?"同名已跳过":t.status==="cancelled"?"已取消":t.status==="queued"?"排队中":t.status==="done"?"上传完成":`上传中 ${t.progress}%`;return `<article class="task image-task ${t.status}"><div class="task-head"><span class="task-name">${svgIcon(t.status==="done"?"check":t.status==="failed"?"x":"image")}<b title="${esc(t.name)}">${esc(t.name)}</b></span><span class="task-status ${t.status}">${fmtSize(t.size||0)} · ${status}</span></div>${t.status==="uploading"?`<div class="bar"><i style="width:${t.progress}%"></i></div>`:t.status==="failed"?`<small class="task-error">${esc(t.message||"上传失败")}</small>`:""}</article>`}
function fd(e){const d=new FormData(e.target);return {username:String(d.get("username")||""),password:String(d.get("password")||"")}}
function fmtSize(n){if(!n)return"0 B";const u=["B","KB","MB","GB","TB"];const i=Math.min(Math.floor(Math.log(n)/Math.log(1024)),u.length-1);return`${(n/1024**i).toFixed(i?1:0)} ${u[i]}`}
function fmtLimit(n){if(n==null)return"不限";if(n===0)return"0 B";const gb=1024**3,mb=1024**2,kb=1024;if(n>=gb)return`${trimNumber(n/gb)} GB`;if(n>=mb)return`${trimNumber(n/mb)} MB`;if(n>=kb)return`${trimNumber(n/kb)} KB`;return`${n} B`}
function trimNumber(n){return Number(n.toFixed(2)).toString()}
function fmtDate(v){return new Date(v*1000).toLocaleString("zh-CN",{hour12:false})}
function toast(m,priority=false){const currentTime=Date.now();if(!priority&&S.toastPriorityUntil>currentTime)return;if(priority)S.toastPriorityUntil=currentTime+4000;S.toast=m;const node=$("appToast");if(node){node.textContent=m;node.hidden=false}setTimeout(()=>{if(S.toast===m){S.toast="";const current=$("appToast");if(current)current.hidden=true}},priority?4000:2200)}
function parseErr(t){try{return JSON.parse(t).error||"请求失败"}catch{return"请求失败"}}
function esc(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]))}
function enc(s){return encodeURIComponent(s)}
</script></body></html>"""


class HttpError(Exception):
    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers


SCHEMA_VERSION = 4


def _mig_1_core_tables(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY,
          username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          salt TEXT NOT NULL,
          role TEXT NOT NULL DEFAULT 'admin',
          disabled INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          token_hash TEXT NOT NULL UNIQUE,
          csrf_token TEXT,
          expires_at INTEGER NOT NULL,
          created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS folders (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          parent_id TEXT NOT NULL DEFAULT 'root',
          name TEXT NOT NULL,
          share_token TEXT UNIQUE,
          folder_category TEXT NOT NULL DEFAULT 'drive',
          sort_order INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_user_parent ON folders(user_id, parent_id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          folder_id TEXT NOT NULL DEFAULT 'root',
          name TEXT NOT NULL,
          storage_path TEXT NOT NULL,
          size INTEGER NOT NULL,
          content_type TEXT NOT NULL,
          download_count INTEGER NOT NULL DEFAULT 0,
          download_bytes INTEGER NOT NULL DEFAULT 0,
          download_limit_bytes INTEGER DEFAULT NULL,
          is_public INTEGER NOT NULL DEFAULT 0,
          share_token TEXT UNIQUE,
          file_category TEXT NOT NULL DEFAULT 'drive',
          sort_order INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user_folder ON files(user_id, folder_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_share ON files(share_token)")


def _mig_2_category_stats_and_sort_order(conn):
    ensure_column(conn, "folders", "share_token", "TEXT")
    ensure_column(conn, "folders", "folder_category", "TEXT NOT NULL DEFAULT 'drive'")
    ensure_column(conn, "files", "download_count", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "files", "download_bytes", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "files", "download_limit_bytes", "INTEGER DEFAULT NULL")
    ensure_column(conn, "files", "file_category", "TEXT NOT NULL DEFAULT 'drive'")
    folders_need_order = ensure_column(conn, "folders", "sort_order", "INTEGER NOT NULL DEFAULT 0")
    files_need_order = ensure_column(conn, "files", "sort_order", "INTEGER NOT NULL DEFAULT 0")
    if folders_need_order:
        initialize_sort_orders(conn, "folders")
    if files_need_order:
        initialize_sort_orders(conn, "files")


def _mig_3_session_csrf_token(conn):
    ensure_column(conn, "sessions", "csrf_token", "TEXT")


def _mig_4_lookup_and_sort_indexes(conn):
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_folders_share ON folders(share_token) WHERE share_token IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_user_category ON folders(user_id, folder_category, parent_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user_category ON files(user_id, file_category, updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_sort ON folders(user_id, folder_category, parent_id, sort_order)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_sort ON files(user_id, file_category, folder_id, sort_order)")


SCHEMA_MIGRATIONS = [
    (1, "initial_core_tables", _mig_1_core_tables),
    (2, "add_category_stats_and_sort_order_columns", _mig_2_category_stats_and_sort_order),
    (3, "add_session_csrf_token_column", _mig_3_session_csrf_token),
    (4, "ensure_lookup_and_sort_indexes", _mig_4_lookup_and_sort_indexes),
]


def init_db():
    os.makedirs(BASE_DIR, exist_ok=True)
    os.makedirs(STORAGE_DIR, exist_ok=True)
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
              version INTEGER PRIMARY KEY,
              name TEXT NOT NULL,
              applied_at INTEGER NOT NULL
            )
            """
        )
        applied = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for version, name, fn in SCHEMA_MIGRATIONS:
            if version in applied:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, now()),
                )
                conn.execute(f"PRAGMA user_version = {int(version)}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        current_uv = conn.execute("PRAGMA user_version").fetchone()[0]
        if current_uv < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")


@contextlib.contextmanager
def write_guard():
    os.makedirs(BASE_DIR, exist_ok=True)
    lock_path = os.path.join(BASE_DIR, ".dxwp-write.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def ensure_column(conn, table, column, definition):
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        return True
    return False


def initialize_sort_orders(conn, table):
    parent_column = "parent_id" if table == "folders" else "folder_id"
    category_column = "folder_category" if table == "folders" else "file_category"
    legacy_order = "name COLLATE NOCASE, id" if table == "folders" else "updated_at DESC, id"
    groups = conn.execute(
        f"SELECT DISTINCT user_id, {category_column} AS category, {parent_column} AS parent_id FROM {table}"
    ).fetchall()
    for group in groups:
        rows = conn.execute(
            f"SELECT id FROM {table} WHERE user_id = ? AND {category_column} = ? AND {parent_column} = ? ORDER BY {legacy_order}",
            (group["user_id"], group["category"], group["parent_id"]),
        ).fetchall()
        for position, row in enumerate(rows):
            conn.execute(f"UPDATE {table} SET sort_order = ? WHERE id = ?", (position, row["id"]))


def next_sort_order(conn, table, user_id, category, parent_id):
    parent_column = "parent_id" if table == "folders" else "folder_id"
    category_column = "folder_category" if table == "folders" else "file_category"
    row = conn.execute(
        f"SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order FROM {table} WHERE user_id = ? AND {category_column} = ? AND {parent_column} = ?",
        (user_id, category, parent_id),
    ).fetchone()
    return int(row["next_order"])


def compact_sort_orders(conn, table, user_id, category, parent_id):
    parent_column = "parent_id" if table == "folders" else "folder_id"
    category_column = "folder_category" if table == "folders" else "file_category"
    rows = conn.execute(
        f"SELECT id FROM {table} WHERE user_id = ? AND {category_column} = ? AND {parent_column} = ? ORDER BY sort_order, id",
        (user_id, category, parent_id),
    ).fetchall()
    for position, row in enumerate(rows):
        conn.execute(f"UPDATE {table} SET sort_order = ? WHERE id = ?", (position, row["id"]))


class Handler(BaseHTTPRequestHandler):
    server_version = "R2DriveVPS/0.1"

    def do_HEAD(self):
        self.route()

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_PUT(self):
        self.route()

    def do_PATCH(self):
        self.route()

    def do_DELETE(self):
        self.route()

    def route(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/"):
                return self.api(path, parsed)
            if path.startswith("/share/folder/"):
                return self.folder_share_route(path, parsed)
            if path.startswith("/share/"):
                return self.share_page(path)
            if path.startswith("/public/"):
                return self.public_file(path)
            if path in ("/favicon.svg", "/favicon.ico") and self.command in ("GET", "HEAD"):
                return self.send_bytes(FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8", "public, max-age=86400")
            if path == "/vendor/sortablejs/Sortable.min.js" and self.command in ("GET", "HEAD"):
                return self.send_asset(os.path.join(SOURCE_DIR, "vendor", "sortablejs", "Sortable.min.js"), "text/javascript; charset=utf-8")
            if self.command in ("GET", "HEAD"):
                return self.html(INDEX_HTML.replace("<title>dx-wp</title>", f"<title>{html.escape(SITE_NAME)}</title>"), kind="spa")
            raise HttpError(404, "Not found")
        except HttpError as exc:
            self.json({"error": exc.message}, exc.status, headers=exc.headers)
        except Exception:
            self.json({"error": "服务器错误"}, 500)

    def api(self, path, parsed):
        if self.command == "GET" and path == "/api/status":
            with db() as conn:
                count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            return self.json({"initialized": count > 0, "siteName": SITE_NAME, "version": APP_VERSION})
        if self.command == "POST" and path == "/api/initialize":
            self.verify_same_origin()
            with write_guard():
                return self.initialize()
        if self.command == "POST" and path == "/api/login":
            self.verify_same_origin()
            return self.login()
        if self.command == "POST" and path == "/api/logout":
            return self.logout()

        user = self.require_auth()
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            self.verify_csrf(user)
            with write_guard():
                return self._api_authed(user, path, parsed)
        return self._api_authed(user, path, parsed)

    def _api_authed(self, user, path, parsed):
        if self.command == "GET" and path == "/api/me":
            hdrs = []
            if not self.csrf_cookie():
                hdrs.append(("Set-Cookie", self.csrf_cookie_header(user["_csrf_token"], SESSION_SECONDS)))
            return self.json({"username": user["username"], "role": user["role"], "csrfToken": user["_csrf_token"]}, headers=hdrs or None)
        if self.command == "GET" and path == "/api/stats":
            return self.stats(user)
        if self.command == "GET" and path == "/api/image-host/files":
            qs = urllib.parse.parse_qs(parsed.query)
            return self.list_image_host_files(user, qs.get("folderId", ["root"])[0])
        if self.command == "GET" and path == "/api/image-host/folders":
            return self.list_image_host_folders(user)
        if self.command == "POST" and path == "/api/image-host/folders":
            return self.create_image_host_folder(user)
        if self.command == "POST" and path == "/api/image-host/upload":
            return self.upload_image_host(user)
        if self.command == "GET" and path == "/api/drive/folders":
            return self.list_folders(user)
        if self.command == "POST" and path == "/api/drive/folders":
            return self.create_folder(user)
        if self.command == "GET" and path == "/api/drive/files":
            qs = urllib.parse.parse_qs(parsed.query)
            return self.list_files(user, qs.get("folderId", ["root"])[0])
        if self.command == "POST" and path == "/api/upload":
            return self.upload(user)
        if self.command == "POST" and path == "/api/items/reorder":
            return self.reorder_items(user)
        if self.command == "POST" and path == "/api/items/move":
            return self.move_items(user)

        match = re.match(r"^/api/image-host/files/([^/]+)$", path)
        if match and self.command == "DELETE":
            return self.delete_image_host_file(user, urllib.parse.unquote(match.group(1)))

        if self.command == "POST" and path == "/api/image-host/files/batch-delete":
            return self.batch_delete_image_host_files(user)
        if self.command == "POST" and path == "/api/image-host/files/batch-move":
            return self.batch_move_image_host_files(user)

        match = re.match(r"^/api/image-host/folders/([^/]+)$", path)
        if match and self.command == "PATCH":
            return self.rename_image_host_folder(user, urllib.parse.unquote(match.group(1)))
        if match and self.command == "DELETE":
            return self.delete_image_host_folder(user, urllib.parse.unquote(match.group(1)))

        match = re.match(r"^/api/drive/folders/([^/]+)/public$", path)
        if match and self.command == "PATCH":
            return self.set_folder_public(user, urllib.parse.unquote(match.group(1)))

        match = re.match(r"^/api/drive/folders/([^/]+)$", path)
        if match and self.command == "PATCH":
            return self.rename_folder(user, urllib.parse.unquote(match.group(1)))
        if match and self.command == "DELETE":
            return self.delete_folder(user, urllib.parse.unquote(match.group(1)))

        match = re.match(r"^/api/drive/files/([^/]+)/download$", path)
        if match and self.command in ("GET", "HEAD"):
            return self.download(user, urllib.parse.unquote(match.group(1)))
        match = re.match(r"^/api/drive/files/([^/]+)/public$", path)
        if match and self.command == "PATCH":
            return self.set_public(user, urllib.parse.unquote(match.group(1)))
        match = re.match(r"^/api/drive/files/([^/]+)$", path)
        if match and self.command == "PATCH":
            return self.rename_file(user, urllib.parse.unquote(match.group(1)))
        if match and self.command == "DELETE":
            return self.delete_file(user, urllib.parse.unquote(match.group(1)))
        raise HttpError(404, "接口不存在")

    def initialize(self):
        body = self.read_json()
        username = clean_name(body.get("username"), "用户名", 3, 32)
        password = body.get("password") or ""
        if len(password) < 10:
            raise HttpError(400, "管理员密码至少 10 位")
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]:
                raise HttpError(409, "系统已初始化")
            salt = secrets.token_hex(16)
            user_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO users (id, username, password_hash, salt, role, disabled, created_at) VALUES (?, ?, ?, ?, 'admin', 0, ?)",
                (user_id, username, hash_password(password, salt), salt, now()),
            )
            user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self.create_session(user)

    def login(self):
        body = self.read_json()
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        ip = self.client_ip()
        retry_after = LOGIN_LIMITER.check(ip, username)
        if retry_after > 0:
            raise HttpError(429, f"登录失败次数过多，请在 {retry_after} 秒后重试", headers={"Retry-After": str(retry_after)})
        with db() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not user or user["disabled"] or not hmac.compare_digest(hash_password(password, user["salt"]), user["password_hash"]):
            LOGIN_LIMITER.record_failure(ip, username)
            raise HttpError(401, "用户名或密码错误")
        LOGIN_LIMITER.record_success(ip, username)
        return self.create_session(user)

    def logout(self):
        self.verify_same_origin()
        token = self.cookie()
        if token:
            with db() as conn:
                session_row = conn.execute(
                    "SELECT id, csrf_token FROM sessions WHERE token_hash = ? AND expires_at > ?",
                    (sha256(token), now()),
                ).fetchone()
                if session_row and session_row["csrf_token"]:
                    self.verify_csrf({"_csrf_token": session_row["csrf_token"]})
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (sha256(token),))
        self.json(
            {"ok": True},
            headers=[
                ("Set-Cookie", self.csrf_cookie_header("", 0)),
                ("Set-Cookie", self.cookie_header("", 0)),
            ],
        )

    def create_session(self, user):
        token = secrets.token_urlsafe(36)
        csrf_token = secrets.token_urlsafe(32)
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
            conn.execute(
                "INSERT INTO sessions (id, user_id, token_hash, csrf_token, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), user["id"], sha256(token), csrf_token, now() + SESSION_SECONDS, now()),
            )
        self.json(
            {"username": user["username"], "role": user["role"], "csrfToken": csrf_token},
            headers=[
                ("Set-Cookie", self.csrf_cookie_header(csrf_token, SESSION_SECONDS)),
                ("Set-Cookie", self.cookie_header(token, SESSION_SECONDS)),
            ],
        )

    def require_auth(self):
        token = self.cookie()
        if not token:
            raise HttpError(401, "请先登录")
        with db() as conn:
            row = conn.execute(
                "SELECT users.*, sessions.id AS _session_id, sessions.csrf_token AS _csrf_token FROM sessions JOIN users ON sessions.user_id = users.id WHERE sessions.token_hash = ? AND sessions.expires_at > ?",
                (sha256(token), now()),
            ).fetchone()
            if not row or row["disabled"]:
                raise HttpError(401, "请先登录")
            user = dict(row)
            if not user.get("_csrf_token"):
                csrf_token = secrets.token_urlsafe(32)
                conn.execute("UPDATE sessions SET csrf_token = ? WHERE id = ?", (csrf_token, user["_session_id"]))
                user["_csrf_token"] = csrf_token
        return user

    def stats(self, user):
        with db() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(size), 0) AS b FROM files WHERE user_id = ? AND file_category = 'drive'",
                (user["id"],),
            ).fetchone()
        self.json({"totalFiles": row["c"], "totalBytes": row["b"]})

    def list_folders(self, user):
        with db() as conn:
            rows = conn.execute("SELECT * FROM folders WHERE user_id = ? AND folder_category = 'drive' ORDER BY parent_id, sort_order, id", (user["id"],)).fetchall()
        self.json([folder_dto(x, self.origin()) for x in rows])

    def create_folder(self, user):
        body = self.read_json()
        name = clean_name(body.get("name"), "文件夹名称", 1, 80)
        parent_id = body.get("parentId") or "root"
        self.assert_folder(user, parent_id)
        folder_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(24)
        ts = now()
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self.name_exists_conn(conn, user["id"], "drive", parent_id, name, "folder"):
                raise HttpError(409, "当前目录已存在同名文件夹")
            sort_order = next_sort_order(conn, "folders", user["id"], "drive", parent_id)
            conn.execute(
                "INSERT INTO folders (id, user_id, parent_id, name, share_token, folder_category, sort_order, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'drive', ?, ?, ?)",
                (folder_id, user["id"], parent_id, name, token, sort_order, ts, ts),
            )
            row = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
        self.json(folder_dto(row, self.origin()))

    def rename_folder(self, user, folder_id):
        if folder_id == "root":
            raise HttpError(400, "不能重命名根目录")
        name = clean_name(self.read_json().get("name"), "文件夹名称", 1, 80)
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
            if not existing:
                raise HttpError(404, "文件夹不存在")
            if name != existing["name"]:
                if self.name_exists_conn(conn, user["id"], "drive", existing["parent_id"], name, "folder", item_id=folder_id):
                    raise HttpError(409, "当前目录已存在同名文件夹")
                conn.execute("UPDATE folders SET name = ?, updated_at = ? WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (name, now(), folder_id, user["id"]))
            row = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
        self.json(folder_dto(row, self.origin()))

    def set_folder_public(self, user, folder_id):
        if folder_id == "root":
            raise HttpError(400, "不能修改根目录分享状态")
        body = self.read_json()
        is_public = 1 if body.get("isPublic") else 0
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
            if not existing:
                raise HttpError(404, "文件夹不存在")
            if is_public:
                token = existing["share_token"] or secrets.token_urlsafe(24)
            else:
                token = None
            if token != existing["share_token"]:
                conn.execute("UPDATE folders SET share_token = ?, updated_at = ? WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (token, now(), folder_id, user["id"]))
            row = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
        self.json(folder_dto(row, self.origin()))

    def delete_folder(self, user, folder_id):
        if folder_id == "root":
            raise HttpError(400, "不能删除根目录")
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT parent_id FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
            if not row:
                raise HttpError(404, "文件夹不存在")
            c1 = conn.execute("SELECT COUNT(*) AS c FROM folders WHERE user_id = ? AND parent_id = ? AND folder_category = 'drive'", (user["id"], folder_id)).fetchone()["c"]
            c2 = conn.execute("SELECT COUNT(*) AS c FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'drive'", (user["id"], folder_id)).fetchone()["c"]
            if c1 or c2:
                raise HttpError(409, "只能删除空文件夹")
            conn.execute("DELETE FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"]))
            compact_sort_orders(conn, "folders", user["id"], "drive", row["parent_id"])
        self.json({"ok": True})

    def list_files(self, user, folder_id):
        self.assert_folder(user, folder_id)
        with db() as conn:
            rows = conn.execute(
                "SELECT * FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'drive' ORDER BY sort_order, id",
                (user["id"], folder_id),
            ).fetchall()
        self.json([file_dto(x, self.origin()) for x in rows])

    def upload(self, user):
        folder_id, conflict_policy, item = self.parse_upload()
        try:
            self.assert_folder(user, folder_id)
            name = clean_name(os.path.basename(item.file_name.decode("utf-8", "replace")), "文件名", 1, MAX_NAME)
        except Exception:
            item.close()
            raise
        file_id = str(uuid.uuid4())
        user_dir = os.path.join(STORAGE_DIR, user["id"])
        os.makedirs(user_dir, exist_ok=True)
        storage_path = os.path.join(user_dir, f"{file_id}-{safe_name(name)}")
        content_type = item.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        try:
            size = copy_upload(item, storage_path)
            token = secrets.token_urlsafe(24)
            ts = now()
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if self.name_exists_conn(conn, user["id"], "drive", folder_id, name, "file"):
                    if conflict_policy == "cancel":
                        raise HttpError(409, "当前目录已存在同名文件")
                    if conflict_policy == "skip":
                        remove_file(storage_path)
                        self.json({"skipped": True, "reason": "name_conflict", "name": name})
                        return
                    name = self.unique_name_conn(conn, user["id"], "drive", folder_id, name, "file")
                sort_order = next_sort_order(conn, "files", user["id"], "drive", folder_id)
                conn.execute(
                    "INSERT INTO files (id, user_id, folder_id, name, storage_path, size, content_type, is_public, share_token, file_category, sort_order, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 'drive', ?, ?, ?)",
                    (file_id, user["id"], folder_id, name, storage_path, size, content_type, token, sort_order, ts, ts),
                )
                row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        except Exception:
            remove_file(storage_path)
            raise
        finally:
            item.close()
        self.json(file_dto(row, self.origin()))

    def list_image_host_folders(self, user):
        with db() as conn:
            rows = conn.execute(
                "SELECT f.*, (SELECT COUNT(*) FROM files i WHERE i.user_id = f.user_id AND i.folder_id = f.id AND i.file_category = 'image_host') AS image_count FROM folders f WHERE f.user_id = ? AND f.folder_category = 'image_host' ORDER BY f.parent_id, f.sort_order, f.id",
                (user["id"],),
            ).fetchall()
        self.json([image_folder_dto(x, self.origin()) for x in rows])

    def create_image_host_folder(self, user):
        body = self.read_json()
        name = clean_name(body.get("name"), "文件夹名称", 1, 80)
        parent_id = body.get("parentId") or "root"
        self.assert_image_folder(user, parent_id)
        folder_id = str(uuid.uuid4())
        ts = now()
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self.name_exists_conn(conn, user["id"], "image_host", parent_id, name, "folder"):
                raise HttpError(409, "当前目录已存在同名文件夹")
            sort_order = next_sort_order(conn, "folders", user["id"], "image_host", parent_id)
            conn.execute(
                "INSERT INTO folders (id, user_id, parent_id, name, share_token, folder_category, sort_order, created_at, updated_at) VALUES (?, ?, ?, ?, NULL, 'image_host', ?, ?, ?)",
                (folder_id, user["id"], parent_id, name, sort_order, ts, ts),
            )
            row = conn.execute("SELECT f.*, 0 AS image_count FROM folders f WHERE f.id = ? AND f.user_id = ?", (folder_id, user["id"])).fetchone()
        self.json(image_folder_dto(row, self.origin()))

    def rename_image_host_folder(self, user, folder_id):
        if folder_id == "root":
            raise HttpError(400, "不能重命名根目录")
        name = clean_name(self.read_json().get("name"), "文件夹名称", 1, 80)
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'image_host'", (folder_id, user["id"])).fetchone()
            if not existing:
                raise HttpError(404, "图床文件夹不存在")
            if name != existing["name"]:
                if self.name_exists_conn(conn, user["id"], "image_host", existing["parent_id"], name, "folder", item_id=folder_id):
                    raise HttpError(409, "当前目录已存在同名文件夹")
                conn.execute("UPDATE folders SET name = ?, updated_at = ? WHERE id = ? AND user_id = ? AND folder_category = 'image_host'", (name, now(), folder_id, user["id"]))
            row = conn.execute("SELECT f.*, (SELECT COUNT(*) FROM files i WHERE i.user_id = f.user_id AND i.folder_id = f.id AND i.file_category = 'image_host') AS image_count FROM folders f WHERE f.id = ? AND f.user_id = ?", (folder_id, user["id"])).fetchone()
        self.json(image_folder_dto(row, self.origin()))

    def delete_image_host_folder(self, user, folder_id):
        if folder_id == "root":
            raise HttpError(400, "不能删除根目录")
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT parent_id FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'image_host'", (folder_id, user["id"])).fetchone()
            if not row:
                raise HttpError(404, "图床文件夹不存在")
            folders = conn.execute("SELECT COUNT(*) AS c FROM folders WHERE user_id = ? AND parent_id = ? AND folder_category = 'image_host'", (user["id"], folder_id)).fetchone()["c"]
            files = conn.execute("SELECT COUNT(*) AS c FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'image_host'", (user["id"], folder_id)).fetchone()["c"]
            if folders or files:
                raise HttpError(409, "文件夹不为空")
            conn.execute("DELETE FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'image_host'", (folder_id, user["id"]))
            compact_sort_orders(conn, "folders", user["id"], "image_host", row["parent_id"])
        self.json({"ok": True})

    def list_image_host_files(self, user, folder_id):
        self.assert_image_folder(user, folder_id)
        with db() as conn:
            rows = conn.execute(
                "SELECT * FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'image_host' ORDER BY sort_order, id",
                (user["id"], folder_id),
            ).fetchall()
        self.json([file_dto(x, self.origin()) for x in rows])

    def upload_image_host(self, user):
        folder_id, conflict_policy, item = self.parse_upload()
        try:
            self.assert_image_folder(user, folder_id)
            name = clean_name(os.path.basename(item.file_name.decode("utf-8", "replace")), "文件名", 1, MAX_NAME)
        except Exception:
            item.close()
            raise
        extension = os.path.splitext(name)[1].lower()
        expected_type = IMAGE_CONTENT_TYPES.get(extension)
        content_type = (item.content_type or "").split(";", 1)[0].strip().lower()
        if not expected_type or content_type not in {expected_type, "image/jpg" if extension in (".jpg", ".jpeg") else expected_type}:
            item.close()
            raise HttpError(400, "不支持该图片格式")
        file_id = str(uuid.uuid4())
        user_dir = os.path.join(STORAGE_DIR, user["id"])
        os.makedirs(user_dir, exist_ok=True)
        storage_path = os.path.join(user_dir, f"{file_id}-{safe_name(name)}")
        try:
            size = copy_upload(item, storage_path)
            if not valid_image_signature(storage_path, extension):
                raise HttpError(400, "不支持该图片格式")
            token = secrets.token_urlsafe(24)
            ts = now()
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if self.name_exists_conn(conn, user["id"], "image_host", folder_id, name, "file"):
                    if conflict_policy == "cancel":
                        raise HttpError(409, "当前目录已存在同名文件")
                    if conflict_policy == "skip":
                        remove_file(storage_path)
                        self.json({"skipped": True, "reason": "name_conflict", "name": name})
                        return
                    name = self.unique_name_conn(conn, user["id"], "image_host", folder_id, name, "file")
                sort_order = next_sort_order(conn, "files", user["id"], "image_host", folder_id)
                conn.execute(
                    "INSERT INTO files (id, user_id, folder_id, name, storage_path, size, content_type, is_public, share_token, file_category, sort_order, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 'image_host', ?, ?, ?)",
                    (file_id, user["id"], folder_id, name, storage_path, size, expected_type, token, sort_order, ts, ts),
                )
                row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ?", (file_id, user["id"])).fetchone()
        except Exception:
            remove_file(storage_path)
            raise
        finally:
            item.close()
        self.json(file_dto(row, self.origin()))

    def reorder_items(self, user):
        body = self.read_json()
        category = body.get("category") if isinstance(body, dict) else None
        item_type = body.get("itemType") if isinstance(body, dict) else None
        parent_id = body.get("parentId") if isinstance(body, dict) else None
        ids = body.get("ids") if isinstance(body, dict) else None
        if category not in ("drive", "image_host") or item_type not in ("folder", "file"):
            raise HttpError(400, "排序类型无效")
        if not isinstance(parent_id, str) or not parent_id:
            raise HttpError(400, "缺少父目录")
        if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
            raise HttpError(400, "ids 必须是字符串数组")
        if len(ids) != len(set(ids)) or len(ids) > 5000:
            raise HttpError(400, "排序项目重复或过多")
        table = "folders" if item_type == "folder" else "files"
        parent_column = "parent_id" if item_type == "folder" else "folder_id"
        category_column = "folder_category" if item_type == "folder" else "file_category"
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self.assert_category_folder_conn(conn, user["id"], category, parent_id)
            rows = conn.execute(
                f"SELECT id FROM {table} WHERE user_id = ? AND {category_column} = ? AND {parent_column} = ? ORDER BY sort_order, id",
                (user["id"], category, parent_id),
            ).fetchall()
            current_ids = [row["id"] for row in rows]
            if len(ids) != len(current_ids) or set(ids) != set(current_ids):
                raise HttpError(409, "目录内容已变化，请刷新后重试")
            for position, item_id in enumerate(ids):
                conn.execute(
                    f"UPDATE {table} SET sort_order = ? WHERE id = ? AND user_id = ? AND {category_column} = ? AND {parent_column} = ?",
                    (position, item_id, user["id"], category, parent_id),
                )
        self.json({"ok": True, "ids": ids})

    def move_items(self, user):
        body = self.read_json()
        category = body.get("category") if isinstance(body, dict) else None
        items = body.get("items") if isinstance(body, dict) else None
        target_id = body.get("folderId") if isinstance(body, dict) else None
        conflict_policy = body.get("conflictPolicy", "cancel") if isinstance(body, dict) else None
        result = self._move_items(user, category, items, target_id, conflict_policy)
        self.json(result)

    def _move_items(self, user, category, items, target_id, conflict_policy):
        if category not in ("drive", "image_host"):
            raise HttpError(400, "分类无效")
        if not isinstance(items, list) or not items or len(items) > 1000:
            raise HttpError(400, "请选择要移动的项目")
        if not isinstance(target_id, str) or not target_id:
            raise HttpError(400, "缺少目标文件夹")
        if conflict_policy not in ("rename", "skip", "cancel"):
            raise HttpError(400, "冲突处理方式无效")
        requested = []
        seen = set()
        for item in items:
            if not isinstance(item, dict) or item.get("type") not in ("folder", "file") or not isinstance(item.get("id"), str) or not item.get("id"):
                raise HttpError(400, "移动项目格式无效")
            key = (item["type"], item["id"])
            if key not in seen:
                seen.add(key)
                requested.append(key)

        moved, skipped, failed = [], [], []
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self.assert_category_folder_conn(conn, user["id"], category, target_id)
            loaded = []
            for item_type, item_id in requested:
                table = "folders" if item_type == "folder" else "files"
                category_column = "folder_category" if item_type == "folder" else "file_category"
                row = conn.execute(
                    f"SELECT * FROM {table} WHERE id = ? AND user_id = ? AND {category_column} = ?",
                    (item_id, user["id"], category),
                ).fetchone()
                if not row:
                    failed.append({"type": item_type, "id": item_id, "reason": "not_found"})
                else:
                    loaded.append((item_type, row))

            selected_folder_ids = {row["id"] for item_type, row in loaded if item_type == "folder"}
            normalized = []
            for item_type, row in loaded:
                parent_id = row["parent_id"] if item_type == "folder" else row["folder_id"]
                if self.has_selected_ancestor(conn, user["id"], category, parent_id, selected_folder_ids):
                    skipped.append({"type": item_type, "id": row["id"], "reason": "covered_by_parent"})
                    continue
                if item_type == "folder" and (target_id == row["id"] or self.folder_is_descendant_conn(conn, user["id"], category, target_id, row["id"])):
                    failed.append({"type": item_type, "id": row["id"], "reason": "cycle"})
                    continue
                normalized.append((item_type, row))

            if conflict_policy == "cancel":
                for item_type, row in normalized:
                    source_parent = row["parent_id"] if item_type == "folder" else row["folder_id"]
                    if source_parent != target_id and self.name_exists_conn(conn, user["id"], category, target_id, row["name"], item_type, row["id"]):
                        raise HttpError(409, f"目标目录已存在同名项目：{row['name']}")

            source_groups = set()
            next_orders = {
                "folder": next_sort_order(conn, "folders", user["id"], category, target_id),
                "file": next_sort_order(conn, "files", user["id"], category, target_id),
            }
            ts = now()
            for item_type, row in normalized:
                table = "folders" if item_type == "folder" else "files"
                parent_column = "parent_id" if item_type == "folder" else "folder_id"
                source_parent = row[parent_column]
                if source_parent == target_id:
                    skipped.append({"type": item_type, "id": row["id"], "reason": "same_folder"})
                    continue
                new_name = row["name"]
                if self.name_exists_conn(conn, user["id"], category, target_id, new_name, item_type, row["id"]):
                    if conflict_policy == "skip":
                        skipped.append({"type": item_type, "id": row["id"], "reason": "name_conflict"})
                        continue
                    new_name = self.unique_name_conn(conn, user["id"], category, target_id, new_name, item_type)
                conn.execute(
                    f"UPDATE {table} SET {parent_column} = ?, name = ?, sort_order = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (target_id, new_name, next_orders[item_type], ts, row["id"], user["id"]),
                )
                next_orders[item_type] += 1
                source_groups.add((table, source_parent))
                moved.append({"type": item_type, "id": row["id"], "name": new_name, "renamed": new_name != row["name"]})
            for table, source_parent in source_groups:
                compact_sort_orders(conn, table, user["id"], category, source_parent)
        return {"moved": moved, "skipped": skipped, "failed": failed}

    def assert_category_folder_conn(self, conn, user_id, category, folder_id):
        if folder_id == "root":
            return
        row = conn.execute(
            "SELECT id FROM folders WHERE id = ? AND user_id = ? AND folder_category = ?",
            (folder_id, user_id, category),
        ).fetchone()
        if not row:
            raise HttpError(404, "目标文件夹不存在")

    def folder_is_descendant_conn(self, conn, user_id, category, folder_id, root_id):
        if folder_id == "root":
            return False
        current = folder_id
        seen = set()
        while current != "root" and current not in seen:
            if current == root_id:
                return True
            seen.add(current)
            row = conn.execute(
                "SELECT parent_id FROM folders WHERE id = ? AND user_id = ? AND folder_category = ?",
                (current, user_id, category),
            ).fetchone()
            if not row:
                return False
            current = row["parent_id"]
        return False

    def has_selected_ancestor(self, conn, user_id, category, folder_id, selected_ids):
        current = folder_id
        seen = set()
        while current != "root" and current not in seen:
            if current in selected_ids:
                return True
            seen.add(current)
            row = conn.execute(
                "SELECT parent_id FROM folders WHERE id = ? AND user_id = ? AND folder_category = ?",
                (current, user_id, category),
            ).fetchone()
            if not row:
                return False
            current = row["parent_id"]
        return False

    def name_exists_conn(self, conn, user_id, category, parent_id, name, item_type, item_id=None):
        folder = conn.execute(
            "SELECT id FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? AND name = ? COLLATE NOCASE AND id != ? LIMIT 1",
            (user_id, category, parent_id, name, item_id or ""),
        ).fetchone()
        file_row = conn.execute(
            "SELECT id FROM files WHERE user_id = ? AND file_category = ? AND folder_id = ? AND name = ? COLLATE NOCASE AND id != ? LIMIT 1",
            (user_id, category, parent_id, name, item_id or ""),
        ).fetchone()
        return bool(folder or file_row)

    def unique_name_conn(self, conn, user_id, category, parent_id, name, item_type):
        stem, extension = (os.path.splitext(name) if item_type == "file" else (name, ""))
        for suffix in range(1, 10001):
            marker = f" ({suffix})"
            max_length = MAX_NAME if item_type == "file" else 80
            safe_extension = extension[: max(0, max_length - len(marker) - 1)]
            candidate_stem = stem[: max(1, max_length - len(marker) - len(safe_extension))]
            candidate = f"{candidate_stem}{marker}{safe_extension}"
            if not self.name_exists_conn(conn, user_id, category, parent_id, candidate, item_type):
                return candidate
        raise HttpError(409, "无法生成不冲突的名称")

    def delete_image_host_file(self, user, file_id):
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'image_host'",
                (file_id, user["id"]),
            ).fetchone()
        if not row:
            raise HttpError(404, "图片不存在")
        try:
            os.remove(row["storage_path"])
        except FileNotFoundError:
            pass
        with db() as conn:
            conn.execute(
                "DELETE FROM files WHERE id = ? AND user_id = ? AND file_category = 'image_host'",
                (file_id, user["id"]),
            )
            compact_sort_orders(conn, "files", user["id"], "image_host", row["folder_id"])
        self.json({"ok": True})

    def batch_delete_image_host_files(self, user):
        body = self.read_json()
        ids = body.get("ids") if isinstance(body, dict) else None
        if not isinstance(ids, list):
            raise HttpError(400, "ids 必须是数组")
        deleted, failed = [], []
        for file_id in dict.fromkeys(str(x) for x in ids if x):
            with db() as conn:
                row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'image_host'", (file_id, user["id"])).fetchone()
            if not row:
                failed.append({"id": file_id, "error": "图片不存在"})
                continue
            try:
                try:
                    os.remove(row["storage_path"])
                except FileNotFoundError:
                    pass
                with db() as conn:
                    conn.execute("DELETE FROM files WHERE id = ? AND user_id = ? AND file_category = 'image_host'", (file_id, user["id"]))
                    compact_sort_orders(conn, "files", user["id"], "image_host", row["folder_id"])
                deleted.append(file_id)
            except Exception:
                failed.append({"id": file_id, "error": "删除失败"})
        self.json({"deleted": deleted, "failed": failed})

    def batch_move_image_host_files(self, user):
        body = self.read_json()
        ids = body.get("ids") if isinstance(body, dict) else None
        folder_id = body.get("folderId") if isinstance(body, dict) else None
        if not isinstance(ids, list):
            raise HttpError(400, "ids 必须是数组")
        if not isinstance(folder_id, str) or not folder_id:
            raise HttpError(400, "缺少目标文件夹")
        unique_ids = list(dict.fromkeys(str(x) for x in ids if x))
        if not unique_ids:
            raise HttpError(400, "请选择图片")
        result = self._move_items(
            user,
            "image_host",
            [{"type": "file", "id": file_id} for file_id in unique_ids],
            folder_id,
            "skip",
        )
        self.json({
            "moved": [item["id"] for item in result["moved"]],
            "skipped": [item["id"] for item in result["skipped"]],
            "failed": result["failed"],
        })

    def rename_file(self, user, file_id):
        body = self.read_json()
        new_name = clean_name(body.get("name"), "文件名", 1, MAX_NAME) if "name" in body else None
        has_limit = "downloadLimitBytes" in body
        limit_val = parse_download_limit(body.get("downloadLimitBytes")) if has_limit else None
        if new_name is None and not has_limit:
            raise HttpError(400, "缺少可更新字段")
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, user["id"])).fetchone()
            if not existing:
                raise HttpError(404, "文件不存在")
            updates = []
            params = []
            if new_name is not None and new_name != existing["name"]:
                if self.name_exists_conn(conn, user["id"], "drive", existing["folder_id"], new_name, "file", item_id=file_id):
                    raise HttpError(409, "当前目录已存在同名文件")
                updates.append("name = ?")
                params.append(new_name)
            if has_limit:
                updates.append("download_limit_bytes = ?")
                params.append(limit_val)
            if updates:
                updates.append("updated_at = ?")
                params.extend([now(), file_id, user["id"]])
                conn.execute(f"UPDATE files SET {', '.join(updates)} WHERE id = ? AND user_id = ?", params)
            row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, user["id"])).fetchone()
        self.json(file_dto(row, self.origin()))

    def set_public(self, user, file_id):
        body = self.read_json()
        is_public = 1 if body.get("isPublic") else 0
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, user["id"])).fetchone()
            if not existing:
                raise HttpError(404, "文件不存在")
            if is_public:
                token = existing["share_token"] if (existing["is_public"] and existing["share_token"]) else secrets.token_urlsafe(24)
            else:
                token = None
            if is_public != existing["is_public"] or token != existing["share_token"]:
                conn.execute("UPDATE files SET is_public = ?, share_token = ?, updated_at = ? WHERE id = ? AND user_id = ?", (is_public, token, now(), file_id, user["id"]))
            row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, user["id"])).fetchone()
        self.json(file_dto(row, self.origin()))

    def delete_file(self, user, file_id):
        row = self.assert_file(user, file_id)
        try:
            os.remove(row["storage_path"])
        except FileNotFoundError:
            pass
        with db() as conn:
            conn.execute("DELETE FROM files WHERE id = ? AND user_id = ?", (file_id, user["id"]))
            compact_sort_orders(conn, "files", user["id"], "drive", row["folder_id"])
        self.json({"ok": True})

    def download(self, user, file_id):
        row = self.assert_file(user, file_id)
        self.send_file(row)

    def share_error_response(self, status, message, hint="请确认链接是否完整，或联系分享者重新获取有效链接。"):
        accept = (self.headers.get("accept") or "").lower()
        if "text/html" in accept:
            body = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(message)} - {html.escape(SITE_NAME)}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <style>
    {SHARE_BASE_CSS}
    .err-body{{display:grid;justify-items:center;text-align:center;gap:12px;padding:10px 4px 6px}}
    .err-body h1{{margin:0;font-size:19px;font-weight:800}}
    .err-body p{{margin:0;color:var(--muted);font-size:13px;line-height:1.65;max-width:340px}}
  </style>
</head>
<body>
  <main>
    <div class="share-top">
      <span class="share-brand"><span class="share-mark">{SHARE_SVG_BRAND}</span><span>{html.escape(SITE_NAME)}</span></span>
      <span class="share-badge">分享提示</span>
    </div>
    <div class="err-body">
      <span class="ico ico-error">{SHARE_SVG_ALERT}</span>
      <h1>{html.escape(message)}</h1>
      <p>{html.escape(hint)}</p>
    </div>
  </main>
</body>
</html>"""
            return self.html(body, status=status)
        raise HttpError(status, message)

    def public_file(self, path):
        if self.command not in ("GET", "HEAD"):
            raise HttpError(405, "方法不允许")
        token = urllib.parse.unquote(path.split("/")[2] if len(path.split("/")) > 2 else "").strip()
        if not token:
            raise HttpError(404, "链接不存在或已失效")
        with db() as conn:
            row = conn.execute("SELECT * FROM files WHERE share_token = ? AND is_public = 1", (token,)).fetchone()
        if not row:
            raise HttpError(404, "链接不存在或已失效")
        self.send_file(row, inline=row["file_category"] == "image_host")

    def share_page(self, path):
        if self.command not in ("GET", "HEAD"):
            raise HttpError(405, "方法不允许")
        token = urllib.parse.unquote(path.split("/")[2] if len(path.split("/")) > 2 else "").strip()
        if not token:
            return self.share_error_response(404, "分享链接不存在或已失效")
        with db() as conn:
            row = conn.execute("SELECT * FROM files WHERE share_token = ? AND is_public = 1", (token,)).fetchone()
        if not row:
            return self.share_error_response(404, "分享链接不存在或已失效")
        if not os.path.exists(row["storage_path"]):
            return self.share_error_response(404, "文件暂不可用", "该分享文件实体不存在或已被移除，请联系分享者。")
        type_label, icon_kind = describe_file_type(row["name"], row["content_type"])
        download_url = f"/public/{urllib.parse.quote(row['share_token'])}/{urllib.parse.quote(row['name'])}"
        body = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(row['name'])} - {html.escape(SITE_NAME)}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <style>
    {SHARE_BASE_CSS}
    .file-hero{{display:flex;align-items:flex-start;gap:14px;margin-bottom:20px}}
    .file-hero-text{{min-width:0;display:grid;gap:5px}}
    .file-hero-text h1{{margin:0;font-size:19px;font-weight:800;line-height:1.35;overflow-wrap:anywhere}}
    .file-hero-sub{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}}
    .meta-list{{display:grid;gap:0;margin:0 0 22px;border:1px solid var(--border);border-radius:9px;overflow:hidden;background:#f8fafc}}
    .meta-row{{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:10px 14px;font-size:13px}}
    .meta-row+.meta-row{{border-top:1px solid var(--border)}}
    .meta-row dt{{color:var(--muted);flex:none}}
    .meta-row dd{{margin:0;font-weight:650;text-align:right;overflow-wrap:anywhere;color:var(--text);font-variant-numeric:tabular-nums}}
    .mime-note{{font-size:11px;color:var(--muted);font-weight:500;margin-left:6px}}
    .share-download-cta{{height:44px;width:100%;border-radius:9px;background:var(--accent);color:#fff;display:inline-flex;align-items:center;justify-content:center;gap:8px;text-decoration:none;font-size:14px;font-weight:750;transition:background .14s,transform .08s}}
    .share-download-cta:hover{{background:var(--accent-hover)}}
    .share-download-cta:active{{transform:translateY(1px)}}
    .share-download-cta:focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
    .share-download-cta svg{{width:17px;height:17px;flex:none}}
    @media(max-width:520px){{main{{padding:18px 16px}}.file-hero-text h1{{font-size:17px}}}}
  </style>
</head>
<body>
  <main>
    <div class="share-top">
      <span class="share-brand"><span class="share-mark">{SHARE_SVG_BRAND}</span><span>{html.escape(SITE_NAME)}</span></span>
      <span class="share-badge">文件分享</span>
    </div>
    <div class="file-hero">
      <span class="ico ico-{icon_kind}">{share_icon_svg(icon_kind)}</span>
      <div class="file-hero-text">
        <h1>{html.escape(row['name'])}</h1>
        <div class="file-hero-sub"><span>{html.escape(format_size(row['size']))}</span><span>·</span><span title="{html.escape(row['content_type'])}">{html.escape(type_label)}</span></div>
      </div>
    </div>
    <dl class="meta-list">
      <div class="meta-row"><dt>文件大小</dt><dd>{html.escape(format_size(row['size']))}</dd></div>
      <div class="meta-row"><dt>文件类型</dt><dd title="{html.escape(row['content_type'])}">{html.escape(type_label)}<span class="mime-note">({html.escape(row['content_type'])})</span></dd></div>
      <div class="meta-row"><dt>更新时间</dt><dd>{html.escape(format_time(row['updated_at']))}</dd></div>
    </dl>
    <a class="share-download-cta" href="{html.escape(download_url)}" download>{SHARE_SVG_DOWNLOAD}下载文件</a>
  </main>
</body>
</html>"""
        self.html(body)

    def folder_share_route(self, path, parsed):
        if self.command not in ("GET", "HEAD"):
            raise HttpError(405, "方法不允许")
        parts = path.split("/")
        token = urllib.parse.unquote(parts[3] if len(parts) > 3 else "").strip()
        if not token:
            return self.share_error_response(404, "文件夹分享链接不存在或已失效")
        with db() as conn:
            root = conn.execute("SELECT * FROM folders WHERE share_token = ? AND folder_category = 'drive'", (token,)).fetchone()
            if not root:
                return self.share_error_response(404, "文件夹分享链接不存在或已失效")
            if len(parts) == 7 and parts[4] == "file" and parts[6] == "download":
                file_id = urllib.parse.unquote(parts[5])
                file_row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, root["user_id"])).fetchone()
                if not file_row or not is_folder_descendant(conn, root["user_id"], file_row["folder_id"], root["id"]):
                    raise HttpError(404, "文件不存在")
                return self.send_file(file_row)
            qs = urllib.parse.parse_qs(parsed.query)
            current_id = qs.get("folderId", [root["id"]])[0]
            if not is_folder_descendant(conn, root["user_id"], current_id, root["id"]):
                return self.share_error_response(404, "文件夹不存在")
            current = root if current_id == root["id"] else conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (current_id, root["user_id"])).fetchone()
            folders = conn.execute("SELECT * FROM folders WHERE user_id = ? AND parent_id = ? AND folder_category = 'drive' ORDER BY sort_order, id", (root["user_id"], current_id)).fetchall()
            files = conn.execute("SELECT * FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'drive' ORDER BY sort_order, id", (root["user_id"], current_id)).fetchall()
            crumb_chain = []
            cursor = current
            seen = set()
            while cursor and cursor["id"] not in seen:
                crumb_chain.append((cursor["id"], cursor["name"]))
                seen.add(cursor["id"])
                if cursor["id"] == root["id"]:
                    break
                cursor = conn.execute("SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (cursor["parent_id"], root["user_id"])).fetchone()
            crumb_chain.reverse()
        title = current["name"] if current else root["name"]
        qtoken = urllib.parse.quote(token)
        crumbs_html = '<span class="crumb-sep">/</span>'.join(
            f'<a href="/share/folder/{html.escape(qtoken)}?folderId={html.escape(urllib.parse.quote(cid))}">{html.escape(cname)}</a>'
            for cid, cname in crumb_chain
        )
        parent_link = ""
        if current and current["id"] != root["id"]:
            parent_id = current["parent_id"] if is_folder_descendant_db(root["user_id"], current["parent_id"], root["id"]) else root["id"]
            parent_link = f'<a class="back" href="/share/folder/{html.escape(qtoken)}?folderId={html.escape(urllib.parse.quote(parent_id))}">{SHARE_SVG_BACK}<span>返回上级目录</span></a>'
        folder_rows = "".join(
            f'<li class="share-folder"><a href="/share/folder/{html.escape(qtoken)}?folderId={html.escape(urllib.parse.quote(row["id"]))}"><span class="ico ico-sm ico-folder">{SHARE_SVG_FOLDER}</span><div class="share-file-info"><b>{html.escape(row["name"])}</b><small>文件夹 · 点击进入</small></div><span class="chev">{SHARE_SVG_CHEVRON}</span></a></li>'
            for row in folders
        )
        file_row_items = []
        for row in files:
            t_label, t_kind = describe_file_type(row["name"], row["content_type"])
            file_row_items.append(
                f'<li class="share-file"><span class="ico ico-sm ico-{t_kind}">{share_icon_svg(t_kind)}</span><div class="share-file-info"><b title="{html.escape(row["name"])}">{html.escape(row["name"])}</b><small title="{html.escape(row["content_type"])}">{html.escape(format_size(row["size"]))} · {html.escape(t_label)} · {html.escape(row["content_type"])}</small></div><a class="download-button" href="/share/folder/{html.escape(qtoken)}/file/{html.escape(urllib.parse.quote(row["id"]))}/download" download>{SHARE_SVG_DOWNLOAD}<span>下载</span></a></li>'
            )
        file_rows = "".join(file_row_items)
        empty = f'<div class="empty-share"><span class="ico ico-folder">{SHARE_SVG_FOLDER}</span><p>这个文件夹是空的</p></div>' if not folders and not files else ""
        body = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} - {html.escape(SITE_NAME)}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <style>
    {SHARE_BASE_CSS}
    main{{width:min(760px,100%)}}
    .folder-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px;flex-wrap:wrap}}
    .folder-head h1{{margin:0;font-size:20px;font-weight:800;overflow-wrap:anywhere}}
    .folder-count{{font-size:12px;color:var(--muted);font-weight:600;font-variant-numeric:tabular-nums}}
    .share-crumbs{{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin-bottom:12px}}
    .share-crumbs a{{color:var(--sub);text-decoration:none;font-weight:650;padding:2px 5px;border-radius:5px}}
    .share-crumbs a:hover{{background:var(--soft);color:var(--text)}}
    .share-crumbs a:last-child{{color:var(--text);font-weight:750}}
    .crumb-sep{{color:#94a3b8}}
    .back{{display:inline-flex;align-items:center;gap:6px;margin:0 0 12px;padding:6px 10px;border:1px solid var(--border);border-radius:8px;color:var(--sub);background:var(--surface);text-decoration:none;font-size:12px;font-weight:700}}
    .back:hover{{background:var(--soft);color:var(--text)}}
    .back svg{{width:14px;height:14px}}
    ul{{list-style:none;padding:0;margin:0;display:grid;gap:8px}}
    .share-folder>a{{display:grid;grid-template-columns:34px minmax(0,1fr) 20px;gap:10px;align-items:center;padding:11px 12px;border:1px solid var(--border);border-radius:9px;color:var(--text);text-decoration:none;transition:background .12s,border-color .12s}}
    .share-folder>a:hover{{background:#f8fafc;border-color:#cbd5e1}}
    .chev{{color:#94a3b8;display:grid;place-items:center}}
    .chev svg{{width:16px;height:16px}}
    .share-file{{display:grid;grid-template-columns:34px minmax(0,1fr) auto;gap:10px;align-items:center;padding:11px 12px;border:1px solid var(--border);border-radius:9px;background:var(--surface)}}
    .share-file-info{{min-width:0;display:grid;gap:3px}}
    .share-file-info b{{font-size:13px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
    .share-file-info small{{font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-variant-numeric:tabular-nums}}
    .download-button{{min-width:82px;height:34px;border-radius:8px;display:inline-flex;align-items:center;justify-content:center;gap:5px;padding:0 12px;border:0;background:var(--accent);color:#fff;text-decoration:none;font-size:12px;font-weight:750;white-space:nowrap;transition:background .14s,transform .08s}}
    .download-button:hover{{background:var(--accent-hover)}}
    .download-button:active{{transform:translateY(1px)}}
    .download-button svg{{width:14px;height:14px;flex:none}}
    .empty-share{{padding:34px 12px;display:grid;justify-items:center;gap:10px;color:var(--muted);text-align:center}}
    .empty-share p{{margin:0;font-size:13px;font-weight:650}}
    @media(max-width:560px){{body{{padding:12px}}main{{padding:18px 14px}}.share-file{{padding:10px;gap:8px}}.download-button{{min-width:74px;padding:0 10px}}}}
  </style>
</head>
<body>
  <main>
    <div class="share-top">
      <span class="share-brand"><span class="share-mark">{SHARE_SVG_BRAND}</span><span>{html.escape(SITE_NAME)}</span></span>
      <span class="share-badge">文件夹分享</span>
    </div>
    <div class="folder-head">
      <h1>{html.escape(title)}</h1>
      <span class="folder-count">{len(folders)} 个文件夹 · {len(files)} 个文件</span>
    </div>
    <div class="share-crumbs">{crumbs_html}</div>
    {parent_link}
    <ul>{folder_rows}{file_rows}</ul>
    {empty}
  </main>
</body>
</html>"""
        self.html(body)

    def assert_folder(self, user, folder_id):
        if folder_id == "root":
            return
        with db() as conn:
            row = conn.execute("SELECT id FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone()
        if not row:
            raise HttpError(404, "文件夹不存在")

    def assert_image_folder(self, user, folder_id):
        if folder_id == "root":
            return
        with db() as conn:
            row = conn.execute("SELECT id FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'image_host'", (folder_id, user["id"])).fetchone()
        if not row:
            raise HttpError(404, "图床文件夹不存在")

    def assert_file(self, user, file_id):
        with db() as conn:
            row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (file_id, user["id"])).fetchone()
        if not row:
            raise HttpError(404, "文件不存在")
        return row

    def send_file(self, row, inline=False):
        if not os.path.exists(row["storage_path"]):
            raise HttpError(404, "文件不存在")
        size = int(row["size"] or 0)
        byte_range = None
        range_header = self.headers.get("Range")
        if range_header:
            try:
                byte_range = parse_range_header(range_header, size)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_security_headers("public")
                self.end_headers()
                return
        start, end = byte_range if byte_range else (0, size - 1)
        content_length = max(0, end - start + 1)
        assert_download_allowed(row, content_length)
        self.send_response(206 if byte_range else 200)
        self.send_header("Content-Type", row["content_type"])
        self.send_header("Accept-Ranges", "bytes")
        self.send_security_headers("public")
        self.send_header("Content-Length", str(content_length))
        if byte_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        disposition = "inline" if inline else "attachment; filename*=UTF-8''" + urllib.parse.quote(row["name"])
        self.send_header("Content-Disposition", disposition)
        self.send_header("Cache-Control", "public, max-age=3600" if row["is_public"] else "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        sent = 0
        completed = False
        try:
            with open(row["storage_path"], "rb") as src:
                src.seek(start)
                remaining = content_length
                while remaining > 0:
                    chunk = src.read(min(DOWNLOAD_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    remaining -= len(chunk)
                completed = sent == content_length
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            record_download(row["id"], sent, completed and not byte_range)

    def parse_upload(self):
        content_type = self.headers.get("Content-Type", "")
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise HttpError(400, "Content-Length 无效")
        if content_length <= 0:
            raise HttpError(400, "上传请求为空")
        if content_length > MAX_UPLOAD_BYTES:
            raise HttpError(413, "上传文件过大")
        if not content_type.lower().startswith("multipart/form-data;"):
            raise HttpError(415, "上传请求必须使用 multipart/form-data")

        fields = {}
        files = []

        def on_field(field):
            if field.field_name:
                fields[field.field_name.decode("utf-8", "replace")] = (field.value or b"").decode("utf-8", "replace")

        def on_file(item):
            files.append(item)

        headers = {
            "Content-Type": content_type.encode("latin-1"),
            "Content-Length": str(content_length).encode("ascii"),
        }
        try:
            parse_form(headers, self.rfile, on_field, on_file)
        except (FormParserError, MultipartParseError, ValueError):
            for item in files:
                item.close()
            raise HttpError(400, "上传请求格式无效")
        upload_files = [item for item in files if item.field_name == b"file" and item.file_name]
        for item in files:
            if item not in upload_files:
                item.close()
        if len(upload_files) != 1:
            for item in upload_files:
                item.close()
            raise HttpError(400, "必须上传一个文件")
        conflict_policy = (fields.get("conflictPolicy") or "auto_rename").strip().lower()
        if conflict_policy not in ("cancel", "skip", "rename", "auto_rename"):
            for item in upload_files:
                item.close()
            raise HttpError(400, "冲突处理策略无效")
        return fields.get("folderId") or "root", conflict_policy, upload_files[0]

    def read_json(self):
        try:
            length = int(self.headers.get("content-length") or "0")
        except ValueError:
            raise HttpError(400, "Content-Length 无效")
        if length <= 0:
            return {}
        if length > MAX_JSON_BYTES:
            raise HttpError(413, "JSON 请求体过大")
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            raise HttpError(400, "请求体必须是 JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "请求体必须是 JSON 对象")
        return data

    def _parse_cookies(self):
        raw = self.headers.get("cookie") or ""
        cookies = http.cookies.SimpleCookie()
        try:
            cookies.load(raw)
        except http.cookies.CookieError:
            return {}
        return {k: m.value for k, m in cookies.items()}

    def cookie(self):
        return self._parse_cookies().get(COOKIE_NAME)

    def csrf_cookie(self):
        return self._parse_cookies().get(CSRF_COOKIE_NAME)

    def is_trusted_proxy(self):
        if os.environ.get("R2_DRIVE_TRUST_PROXY") == "1":
            return True
        peer = (self.client_address[0] if self.client_address else "").strip()
        try:
            addr = ipaddress.ip_address(peer)
            return addr.is_loopback or addr.is_private
        except ValueError:
            return False

    def client_ip(self):
        peer = (self.client_address[0] if self.client_address else "unknown").strip()
        if self.is_trusted_proxy():
            xff = self.headers.get("x-forwarded-for") or ""
            for part in xff.split(","):
                cand = part.strip()
                try:
                    ipaddress.ip_address(cand)
                    return cand
                except ValueError:
                    continue
            xri = (self.headers.get("x-real-ip") or "").strip()
            try:
                ipaddress.ip_address(xri)
                return xri
            except ValueError:
                pass
        return peer

    def forwarded_proto(self):
        if not self.is_trusted_proxy():
            return "http"
        raw = (self.headers.get("x-forwarded-proto") or "http").split(",", 1)[0].strip().lower()
        return raw if raw in ("http", "https") else "http"

    def cookie_header(self, value, max_age):
        secure = "; Secure" if self.forwarded_proto() == "https" else ""
        return f"{COOKIE_NAME}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"

    def csrf_cookie_header(self, value, max_age):
        secure = "; Secure" if self.forwarded_proto() == "https" else ""
        return f"{CSRF_COOKIE_NAME}={value}; Path=/; SameSite=Lax; Max-Age={max_age}{secure}"

    def origin(self):
        proto = self.forwarded_proto()
        trusted_host = self.headers.get("x-forwarded-host") if self.is_trusted_proxy() else None
        raw_host = trusted_host or self.headers.get("host") or f"127.0.0.1:{self.server.server_port}"
        host = raw_host.split(",", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9._:\[\]-]+", host):
            host = f"127.0.0.1:{self.server.server_port}"
        return f"{proto}://{host}"

    def verify_same_origin(self):
        fetch_site = (self.headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "none"):
            raise HttpError(403, "跨站请求被拒绝")
        expected = self.origin().lower()
        req_origin = (self.headers.get("origin") or "").strip()
        if req_origin:
            if req_origin.lower() == "null" or req_origin.rstrip("/").lower() != expected:
                raise HttpError(403, "来源域名不匹配")
            return
        referer = (self.headers.get("referer") or "").strip()
        if referer:
            parsed = urllib.parse.urlsplit(referer)
            ref_origin = f"{parsed.scheme}://{parsed.netloc}".lower() if parsed.scheme and parsed.netloc else ""
            if not ref_origin or ref_origin != expected:
                raise HttpError(403, "来源域名不匹配")

    def verify_csrf(self, user):
        self.verify_same_origin()
        expected = user.get("_csrf_token") or ""
        provided = (self.headers.get("x-csrf-token") or "").strip()
        if not expected or not provided or not hmac.compare_digest(provided, expected):
            raise HttpError(403, "安全校验失败，请刷新页面后重试")

    def send_security_headers(self, kind="api"):
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind in ("share", "public"):
            self.send_header("Referrer-Policy", "no-referrer")
        else:
            self.send_header("Referrer-Policy", "same-origin")
        if kind in ("spa", "share", "api"):
            self.send_header("X-Frame-Options", "DENY")
        if kind in ("spa", "share"):
            self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if kind == "share":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
        elif kind == "spa":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'",
            )

    def html(self, body, status=200, kind="share"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_security_headers(kind)
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def send_bytes(self, data, content_type, cache_control="no-store"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.send_security_headers("asset")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def send_asset(self, path, content_type):
        try:
            with open(path, "rb") as src:
                data = src.read()
        except FileNotFoundError:
            raise HttpError(404, "资源不存在")
        self.send_bytes(data, content_type, "public, max-age=31536000, immutable")

    def json(self, body, status=200, headers=None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_security_headers("api")
        if isinstance(headers, dict):
            for key, value in headers.items():
                self.send_header(key, value)
        elif headers:
            for key, value in headers:
                self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def log_message(self, fmt, *args):
        return


def folder_dto(row, origin=None):
    share_path = f"/share/folder/{urllib.parse.quote(row['share_token'])}" if row["share_token"] else None
    share_url = f"{origin}{share_path}" if origin and share_path else share_path
    return {
        "id": row["id"],
        "parentId": row["parent_id"],
        "name": row["name"],
        "isPublic": bool(row["share_token"]),
        "shareUrl": share_url,
        "sortOrder": row["sort_order"],
        "updatedAt": row["updated_at"],
    }


def image_folder_dto(row, origin=None):
    return {
        "id": row["id"],
        "parentId": row["parent_id"],
        "name": row["name"],
        "folderCategory": row["folder_category"],
        "imageCount": row["image_count"] if "image_count" in row.keys() else 0,
        "sortOrder": row["sort_order"],
        "updatedAt": row["updated_at"],
    }


def file_dto(row, origin=None):
    public_path = f"/public/{urllib.parse.quote(row['share_token'])}" if row["is_public"] and row["share_token"] else None
    share_path = f"/share/{urllib.parse.quote(row['share_token'])}" if row["is_public"] and row["share_token"] else None
    public_url = f"{origin}{public_path}" if origin and public_path else public_path
    share_url = f"{origin}{share_path}" if origin and share_path else share_path
    return {
        "id": row["id"],
        "folderId": row["folder_id"],
        "name": row["name"],
        "size": row["size"],
        "contentType": row["content_type"],
        "fileCategory": row["file_category"],
        "sortOrder": row["sort_order"],
        "downloadCount": row["download_count"],
        "downloadBytes": row["download_bytes"],
        "downloadLimitBytes": row["download_limit_bytes"],
        "isPublic": bool(row["is_public"]),
        "publicUrl": public_url,
        "shareUrl": share_url,
        "downloadUrl": f"/api/drive/files/{urllib.parse.quote(row['id'])}/download",
        "updatedAt": row["updated_at"],
    }


def is_folder_descendant(conn, user_id, folder_id, root_id):
    if folder_id == root_id:
        return True
    current = folder_id
    seen = set()
    while current and current != "root" and current not in seen:
        seen.add(current)
        row = conn.execute("SELECT id, parent_id FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (current, user_id)).fetchone()
        if not row:
            return False
        if row["parent_id"] == root_id:
            return True
        current = row["parent_id"]
    return False


def is_folder_descendant_db(user_id, folder_id, root_id):
    with db() as conn:
        return is_folder_descendant(conn, user_id, folder_id, root_id)


def parse_range_header(header, size):
    if size <= 0:
        raise ValueError("empty file has no satisfiable byte range")
    if not header.startswith("bytes="):
        raise ValueError("unsupported range unit")
    spec = header[6:].strip()
    if "," in spec or "-" not in spec:
        raise ValueError("unsupported range")
    start_text, end_text = spec.split("-", 1)
    if not start_text:
        if not end_text or not end_text.isdigit():
            raise ValueError("invalid suffix range")
        suffix = int(end_text)
        if suffix <= 0:
            raise ValueError("invalid suffix range")
        start = max(size - suffix, 0)
        end = size - 1
    else:
        if not start_text.isdigit() or (end_text and not end_text.isdigit()):
            raise ValueError("invalid range")
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
        if start >= size or start > end:
            raise ValueError("unsatisfiable range")
        end = min(end, size - 1)
    return start, end


def record_download(file_id, sent_bytes, completed):
    sent_bytes = max(0, int(sent_bytes or 0))
    if sent_bytes <= 0 and not completed:
        return
    with write_guard():
        with db() as conn:
            conn.execute(
                "UPDATE files SET download_count = COALESCE(download_count, 0) + ?, download_bytes = COALESCE(download_bytes, 0) + ? WHERE id = ?",
                (1 if completed else 0, sent_bytes, file_id),
            )


def assert_download_allowed(row, expected_bytes=None):
    limit = row["download_limit_bytes"]
    if limit is None:
        return
    used = int(row["download_bytes"] or 0)
    limit = int(limit)
    if used >= limit:
        raise HttpError(403, "该文件下载流量已达到限制")
    if expected_bytes is not None and used + int(expected_bytes or 0) > limit:
        raise HttpError(403, "该文件下载流量已达到限制")


def parse_download_limit(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise HttpError(400, "流量限制必须是非负整数")
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            return None
        if not re.fullmatch(r"\d+", value):
            raise HttpError(400, "流量限制必须是非负整数")
        value = int(value)
    if not isinstance(value, int) or value < 0:
        raise HttpError(400, "流量限制必须是非负整数")
    return value


def clean_name(value, label, min_len, max_len):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise HttpError(400, f"{label}必须是字符串")
    name = value.strip()
    if len(name) < min_len:
        raise HttpError(400, f"{label}太短")
    if len(name) > max_len:
        raise HttpError(400, f"{label}不能超过 {max_len} 个字符")
    if "/" in name or "\\" in name or "\0" in name:
        raise HttpError(400, f"{label}不能包含路径分隔符")
    return name


def safe_name(name):
    return re.sub(r"[^A-Za-z0-9._()-]+", "_", name)[:120] or "file"


def valid_image_signature(path, extension):
    with open(path, "rb") as src:
        header = src.read(16)
    if extension in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if extension == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if extension == ".gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if extension == ".webp":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    return False


def copy_upload(item, destination):
    item.file_object.seek(0)
    written = 0
    with open(destination, "xb") as out:
        while True:
            chunk = item.file_object.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            out.write(chunk)
    return written


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass



SHARE_SVG_BRAND = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M4 9.5a2 2 0 0 1 2-2h3.6l1.7 2H18a2 2 0 0 1 2 2v6.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-8.5z"/>'
    '<path d="M9 14.5h6"/></svg>'
)
SHARE_SVG_DOWNLOAD = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
    '<polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg>'
)
SHARE_SVG_FOLDER = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>'
)
SHARE_SVG_BACK = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>'
)
SHARE_SVG_CHEVRON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="m9 18 6-6-6-6"/></svg>'
)
SHARE_SVG_ALERT = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg>'
)


def describe_file_type(name, content_type):
    ext = os.path.splitext(name or "")[1].lower()
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    ext_map = {
        ".txt": ("文本文档", "text"),
        ".md": ("Markdown 文档", "text"),
        ".log": ("日志文件", "text"),
        ".json": ("JSON 数据", "text"),
        ".csv": ("CSV 表格", "text"),
        ".xml": ("XML 文档", "text"),
        ".pdf": ("PDF 文档", "pdf"),
        ".zip": ("ZIP 压缩包", "archive"),
        ".rar": ("RAR 压缩包", "archive"),
        ".7z": ("7Z 压缩包", "archive"),
        ".tar": ("TAR 归档", "archive"),
        ".gz": ("GZ 压缩包", "archive"),
        ".apk": ("Android 安装包", "apk"),
        ".exe": ("Windows 可执行程序", "exe"),
        ".msi": ("Windows 安装包", "exe"),
        ".dmg": ("macOS 映像", "exe"),
        ".deb": ("Debian 安装包", "exe"),
        ".iso": ("磁盘映像", "disc"),
        ".wim": ("Windows 映像", "disc"),
        ".img": ("磁盘映像", "disc"),
        ".jpg": ("JPEG 图片", "image"),
        ".jpeg": ("JPEG 图片", "image"),
        ".png": ("PNG 图片", "image"),
        ".webp": ("WEBP 图片", "image"),
        ".gif": ("GIF 图片", "image"),
        ".mp4": ("MP4 视频", "video"),
        ".mkv": ("MKV 视频", "video"),
        ".mov": ("MOV 视频", "video"),
        ".webm": ("WebM 视频", "video"),
        ".mp3": ("MP3 音频", "audio"),
        ".wav": ("WAV 音频", "audio"),
        ".flac": ("FLAC 音频", "audio"),
    }
    if ext in ext_map:
        return ext_map[ext]
    if ct == "text/plain":
        return ("文本文档", "text")
    if ct == "application/pdf":
        return ("PDF 文档", "pdf")
    if ct == "application/zip":
        return ("ZIP 压缩包", "archive")
    if ct.startswith("image/"):
        return ("图片文件", "image")
    if ct.startswith("video/"):
        return ("视频文件", "video")
    if ct.startswith("audio/"):
        return ("音频文件", "audio")
    if ct.startswith("text/"):
        return ("文本文件", "text")
    return ("普通文件", "file")


def share_icon_svg(kind):
    paths = {
        "text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
        "pdf": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M9 15h6"/><path d="M9 11h3"/>',
        "archive": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 12h.01"/><path d="M10 16h.01"/><path d="M10 8h.01"/>',
        "apk": '<rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/>',
        "exe": '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
        "disc": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
        "image": '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
        "video": '<rect width="18" height="14" x="3" y="5" rx="2"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/>',
        "audio": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
        "file": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
    }
    inner = paths.get(kind, paths["file"])
    return f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>'


SHARE_BASE_CSS = """
*{box-sizing:border-box}
:root{--accent:#2563eb;--accent-hover:#1d4ed8;--accent-soft:#eff6ff;--bg:#f8fafc;--surface:#fff;--soft:#f1f5f9;--text:#18181b;--sub:#475569;--muted:#64748b;--border:#e2e8f0;--danger:#dc2626;--danger-soft:#fef2f2;font-family:Inter,"Noto Sans SC",system-ui,-apple-system,sans-serif;color:var(--text);background:var(--bg)}
html,body{margin:0;padding:0;background:var(--bg)}
body{min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:max(16px,env(safe-area-inset-top)) 16px max(16px,env(safe-area-inset-bottom))}
main{width:min(540px,100%);background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:24px;box-shadow:0 8px 30px rgba(15,23,42,.06)}
.share-top{display:flex;align-items:center;justify-content:space-between;gap:12px;padding-bottom:16px;margin-bottom:20px;border-bottom:1px solid #f1f5f9}
.share-brand{display:inline-flex;align-items:center;gap:9px;font-weight:800;font-size:15px;color:var(--text);letter-spacing:-.02em}
.share-mark{width:30px;height:30px;border-radius:8px;background:var(--accent);color:#fff;display:grid;place-items:center;flex:none}
.share-mark svg{width:18px;height:18px;display:block}
.share-badge{font-size:11px;font-weight:700;color:var(--accent);background:var(--accent-soft);border:1px solid #bfdbfe;padding:3px 9px;border-radius:99px}
.ico{width:46px;height:46px;border-radius:11px;display:grid;place-items:center;flex:none}
.ico svg{width:24px;height:24px;display:block}
.ico-sm{width:34px;height:34px;border-radius:8px}
.ico-sm svg{width:18px;height:18px}
.ico-folder{background:#eff6ff;color:#2563eb}.ico-archive{background:#fffbeb;color:#d97706}.ico-pdf{background:#fef2f2;color:#dc2626}.ico-text{background:#f1f5f9;color:#475569}.ico-apk{background:#ecfdf5;color:#059669}.ico-exe{background:#eef2ff;color:#4f46e5}.ico-disc{background:#f5f3ff;color:#7c3aed}.ico-image{background:#f0f9ff;color:#0284c7}.ico-video{background:#faf5ff;color:#9333ea}.ico-audio{background:#f0fdfa;color:#0d9488}.ico-file{background:#f1f5f9;color:#475569}.ico-error{background:var(--danger-soft);color:var(--danger)}
"""

def format_size(size):
    size = int(size or 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"


def format_time(timestamp):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(timestamp or 0)))


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 210000).hex()


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


def now():
    return int(time.time())


if __name__ == "__main__":
    init_db()
    host = os.environ.get("R2_DRIVE_HOST", "127.0.0.1")
    port = int(os.environ.get("R2_DRIVE_PORT", "8090"))
    ThreadingHTTPServer((host, port), Handler).serve_forever()

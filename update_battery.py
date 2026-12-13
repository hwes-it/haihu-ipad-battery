#!/usr/bin/env python3
"""從 Jamf Pro API 抓全校 iPad 電量，產生 data.json。

由 GitHub Actions 定時執行。憑證只從環境變數讀（GitHub Secrets）：
  JAMF_BASE_URL   例 https://twmoetyc034620.jamfcloud.com
  JAMF_CLIENT_ID / JAMF_CLIENT_SECRET  Jamf API Client（唯讀角色）
不要把憑證寫進程式或 repo。
"""
import base64, json, os, re, sys, urllib.parse, urllib.request
from datetime import datetime, timezone

CARTS = [("A","A 車（五年甲班）",21),("B","B 車（五年乙班）",24),
         ("C","C 車（六年甲班）",21),("D","D 車（六年乙班）",21),
         ("E","E 車（六年丙班）",18),("F","F 車（四年甲班）",21),
         ("G","G 車（四年乙班）",21),("H","H 車（四年丙班）",20),
         ("I","I 車（三年甲班）",23),("J","J 車（三年乙班）",22)]
SIZE = {k:n for k,_,n in CARTS}
NAME_RE = re.compile(r"^([A-J])(-?)(\d{1,2})$")

def canonical(cart, slot):
    return f"{cart}-{slot:02d}" if cart in ("A","B") else f"{cart}{slot:02d}"

def transform(devices):
    """devices: [(name, battery, reportedAt)] -> data.json payload（海湖命名規則）"""
    found, extra = {}, {"T":[],"S":[],"X":[]}
    for name, battery, reported in devices:
        if not name: continue
        def make(slot, code, teacher=False):
            return {"slot":slot,"code":code,"teacher":teacher,"battery":battery,
                    "reportedAt":reported,"flags":[]}
        m = NAME_RE.match(name.strip().upper().replace(" ",""))
        if m:
            cart, hyphen, slot = m.group(1), m.group(2), int(m.group(3))
            # A、B 車正機有橫線，C 車起無橫線；不符者（如 C-04～C-13）是備用機
            if (cart in ("A","B") and not hyphen) or (cart not in ("A","B") and hyphen):
                extra["S"].append(make(len(extra["S"])+1, name.strip())); continue
            if slot < 1 or (cart,slot) in found:
                extra["X"].append(make(len(extra["X"])+1, name.strip())); continue
            found[(cart,slot)] = make(slot, canonical(cart,slot)); continue
        if re.match(r"^T\d", name.strip().upper()):
            extra["T"].append(make(len(extra["T"])+1, name.strip(), teacher=True))
        elif "備" in name:
            extra["S"].append(make(len(extra["S"])+1, name.strip()))
        else:
            extra["X"].append(make(len(extra["X"])+1, name.strip()))
    carts = []
    for cart,label,size in CARTS:
        actual = max([size]+[s for c,s in found if c==cart])
        devices_out = [found.get((cart,s), {"slot":s,"code":canonical(cart,s),
                        "teacher":False,"battery":None,"reportedAt":None,"flags":[]})
                       for s in range(1,actual+1)]
        carts.append({"key":cart,"label":label,"devices":devices_out})
    for key,label in (("T","老師機"),("S","備用機"),("X","其他")):
        if extra[key]:
            ds = sorted(extra[key], key=lambda d:d["code"])
            for i,d in enumerate(ds,1): d["slot"]=i
            carts.append({"key":key,"label":label,"devices":ds})
    return {"generatedAt":datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "thresholds":{"low":50,"critical":20,"nightFull":80,"staleHours":72},
            "note":"Jamf API 自動更新；電量為裝置最後回報值，非即時。",
            "carts":carts}

def fetch_devices(base):
    # 優先用唯讀 API Client；沒有時改用 Jamf 管理帳號密碼（阿凱老師原版做法，
    # 不需要 API Roles 權限，帳號有 Read Mobile Devices 即可）
    if os.environ.get("JAMF_CLIENT_ID") and os.environ.get("JAMF_CLIENT_SECRET"):
        token_req = urllib.request.Request(
            base + "/api/oauth/token",
            data=urllib.parse.urlencode({"grant_type":"client_credentials",
                "client_id":os.environ["JAMF_CLIENT_ID"],
                "client_secret":os.environ["JAMF_CLIENT_SECRET"]}).encode(),
            headers={"Content-Type":"application/x-www-form-urlencoded"})
        with urllib.request.urlopen(token_req, timeout=60) as r:
            token = json.load(r)["access_token"]
    else:
        basic = base64.b64encode(
            f'{os.environ["JAMF_USER"]}:{os.environ["JAMF_PASSWORD"]}'.encode()).decode()
        token_req = urllib.request.Request(base + "/api/v1/auth/token", method="POST",
            headers={"Authorization":"Basic " + basic, "Accept":"application/json"})
        with urllib.request.urlopen(token_req, timeout=60) as r:
            token = json.load(r)["token"]
    devices, page = [], 0
    while True:
        q = urllib.parse.urlencode({"page":page,"page-size":200,
            "section":"GENERAL","section":"HARDWARE"}, doseq=True)
        # urlencode 無法重複 key，改手動組
        q = f"page={page}&page-size=200&section=GENERAL&section=HARDWARE"
        req = urllib.request.Request(base + "/api/v2/mobile-devices/detail?" + q,
            headers={"Authorization":f"Bearer {token}","Accept":"application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.load(r)
        for d in data.get("results",[]):
            g, h = d.get("general") or {}, d.get("hardware") or {}
            devices.append((g.get("displayName"), h.get("batteryLevel"),
                            g.get("lastInventoryUpdateDate")))
        total = data.get("totalCount", len(devices))
        page += 1
        if len(devices) >= total or not data.get("results"): break
    return devices

def main():
    has_client = os.environ.get("JAMF_CLIENT_ID") and os.environ.get("JAMF_CLIENT_SECRET")
    has_account = os.environ.get("JAMF_USER") and os.environ.get("JAMF_PASSWORD")
    if not os.environ.get("JAMF_BASE_URL") or not (has_client or has_account):
        print("Jamf Secrets 尚未設定，跳過本次自動更新（網站維持手動匯入資料）")
        return 0
    base = os.environ["JAMF_BASE_URL"].rstrip("/")
    devices = fetch_devices(base)
    if len(devices) < 100:
        print(f"只抓到 {len(devices)} 台，疑似異常，不覆寫 data.json", file=sys.stderr)
        return 1
    payload = transform(devices)
    with open("data.json","w",encoding="utf-8") as f:
        json.dump(payload,f,ensure_ascii=False,indent=2)
    has = sum(1 for c in payload["carts"] for d in c["devices"] if d["battery"] is not None)
    print(f"已更新 data.json：Jamf 共 {len(devices)} 台，有電量 {has} 台")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

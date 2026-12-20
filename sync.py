"""Convert a MoonTV-style API list to TVBox and CMSPlayer configurations."""
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
import argparse
import json

UPSTREAM = "https://raw.githubusercontent.com/666zmy/MoonTV/refs/heads/main/config.json"
MAX_BYTES = 2 * 1024 * 1024

def convert(data):
    raw = data["api_site"]
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Missing or empty api_site")
    seen = set()
    entries = []
    skipped = Counter()
    for key, v in raw.items():
        if not isinstance(v, dict) or not isinstance(v.get("api"), str) or not isinstance(v.get("name"), str):
            skipped["invalid"] += 1
            continue
        api = v["api"].strip()
        name = v["name"].strip()
        try:
            p = urlsplit(api)
            if p.scheme != "https" or not p.hostname or p.username or p.password:
                skipped["non_https_or_invalid"] += 1
                continue
            canonical = urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), p.query, ""))
        except ValueError:
            skipped["invalid"] += 1
            continue
        if canonical in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(canonical)
        entries.append((key, name, api, p))
    if not entries:
        raise ValueError("No valid sources: refusing to replace existing config")
    names = Counter(name for _, name, _, _ in entries)
    sites = []
    for key, name, api, p in entries:
        if names[name] > 1:
            name += f" ({p.hostname})"
        enabled = int(bool(p.path.strip("/")))
        if not enabled:
            name += "（待验证）"
        sites.append({
            "key": "moon_" + key,
            "name": name, "type": 1, "api": api,
            "searchable": enabled, "quickSearch": enabled, "filterable": 0,
        })
    print(f"Retained {len(sites)} of {len(raw)}; skipped {dict(skipped)}")
    return {"sites": sites}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, help="Use local JSON instead of upstream (for tests)")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "config.json")
    args = parser.parse_args()
    if args.input:
        raw = args.input.read_bytes()
    else:
        request = Request(UPSTREAM, headers={"User-Agent": "tvbox-config-sync/1.0", "Accept": "application/json"})
        with urlopen(request, timeout=30) as response:
            raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Input exceeds size limit")
    result = convert(json.loads(raw.decode("utf-8-sig")))
    cmsplayer = [
        {"name": site["name"], "api": site["api"]}
        for site in result["sites"]
        if site["searchable"] == 1
    ]
    if not cmsplayer:
        raise ValueError("No CMSPlayer API endpoints: refusing to replace existing configurations")
    for path, data in (
        (args.output, result),
        (args.output.with_name("cmsplayer.json"), cmsplayer),
    ):
        output = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        temp = path.with_suffix(".json.tmp")
        temp.write_text(output, encoding="utf-8")
        temp.replace(path)
    print(f"TVBox: {len(result['sites'])}; CMSPlayer: {len(cmsplayer)}")

if __name__ == "__main__":
    main()

"""Check CMS response structure without downloading or saving any video content."""
import concurrent.futures
import datetime
import ipaddress
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIMIT = 2 * 1024 * 1024

def check_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        raise ValueError("non_https_or_invalid_url")
    if p.port not in (None, 443):
        raise ValueError("nonstandard_port")
    addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("nonpublic_address")

class PublicRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 3
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def category_for_status(code):
    if code in (401, 403, 407, 429, 451):
        return "restricted"
    if code in (404, 410):
        return "missing"
    if code >= 500:
        return "server_error"
    return "http_error"

def probe(api, action):
    started = time.monotonic()
    result = {"action": action}
    try:
        p = urllib.parse.urlsplit(api)
        query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if k not in ("ac", "pg")]
        query.extend([("ac", action), ("pg", "1")])
        target = urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(query), ""))
        check_url(target)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), PublicRedirect())
        request = urllib.request.Request(target, headers={
            "User-Agent": "Mozilla/5.0 (compatible; CMS-API-Health/1.0)",
            "Accept": "application/json, text/plain, */*",
        })
        with opener.open(request, timeout=10) as response:
            result["http"] = response.status
            body = response.read(LIMIT + 1)
        if len(body) > LIMIT:
            result["status"] = "too_large"
        else:
            try:
                data = json.loads(body.decode("utf-8-sig"))
            except (ValueError, UnicodeError):
                stripped = body.lstrip().lower()
                result["status"] = "html" if stripped.startswith((b"<!doctype html", b"<html", b"<head")) else "non_json"
            else:
                rows = data.get("list") if isinstance(data, dict) else None
                if not isinstance(rows, list):
                    result["status"] = "not_cms_json"
                elif not rows:
                    result["status"] = "empty"
                else:
                    valid = [r for r in rows if isinstance(r, dict) and r.get("vod_id") is not None and isinstance(r.get("vod_name"), str)]
                    plays = sum(1 for r in valid if isinstance(r.get("vod_play_url"), str) and r["vod_play_url"].strip())
                    result.update(records=len(rows), valid_records=len(valid), records_with_play_field=plays)
                    result["status"] = "ok" if valid and (action != "detail" or plays) else "incompatible_fields"
    except urllib.error.HTTPError as e:
        result.update(status=category_for_status(e.code), http=e.code)
    except Exception as e:
        reason = e.reason if isinstance(e, urllib.error.URLError) else e
        if isinstance(reason, (TimeoutError, socket.timeout)):
            status = "timeout"
        elif isinstance(reason, socket.gaierror):
            status = "dns_error"
        elif isinstance(reason, ssl.SSLError):
            status = "tls_error"
        elif isinstance(reason, ValueError):
            status = "invalid_url_or_redirect"
        else:
            status = "network_error"
        result["status"] = status
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return result

def check(source):
    a = probe(source["api"], "list")
    b = probe(source["api"], "detail")
    attempts = [a, b]
    # Retry only potentially transient failures, keeping both results.
    transient = {"timeout", "dns_error", "network_error", "server_error", "tls_error"}
    if a["status"] in transient and b["status"] in transient:
        time.sleep(0.5)
        attempts += [probe(source["api"], "list"), probe(source["api"], "detail")]
    lists = [x for x in attempts if x["action"] == "list"]
    details = [x for x in attempts if x["action"] == "detail"]
    states = {x["status"] for x in attempts}
    if any(x["status"] == "ok" for x in lists) and any(x["status"] == "ok" for x in details):
        verdict = "ok"
    elif "ok" in states or "empty" in states or "incompatible_fields" in states:
        verdict = "partial"
    elif "restricted" in states or "html" in states:
        verdict = "restricted_or_html"
    elif states == {"missing"}:
        verdict = "not_found"
    elif states.issubset({"non_json", "not_cms_json", "missing"}):
        verdict = "format_error"
    else:
        verdict = "network_or_server_error"
    return {"name": source["name"], "api": source["api"], "verdict": verdict, "checks": attempts}

def main():
    sources = json.loads((ROOT / "cmsplayer.json").read_text(encoding="utf-8"))
    if not isinstance(sources, list) or not sources:
        raise ValueError("No source list")
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(check, sources))
    counts = dict(Counter(x["verdict"] for x in results))
    report = {"checked_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "location": "GitHub Actions runner",
              "method": "ac=list and ac=detail; metadata only; not playback testing",
              "total": len(results), "counts": counts, "results": results}
    path = ROOT / "health-report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total": len(results), **counts}, ensure_ascii=False))

if __name__ == "__main__":
    main()

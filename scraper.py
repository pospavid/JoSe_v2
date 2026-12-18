#!/usr/bin/env python3
import hashlib, json, pathlib, sys, datetime as dt
from urllib.parse import urljoin

import requests, yaml
from bs4 import BeautifulSoup
from dateutil import parser as dparser
from feedgen.feed import FeedGenerator

ROOT = pathlib.Path(__file__).parent
STATE, OUT = ROOT / "state", ROOT / "docs" / "feeds"
UA = "Mozilla/5.0 (compatible; rss-scraper/1.0)"
FIELDS = ("title", "link", "summary", "date", "image")


def fetch(site):
    if site.get("render"):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(user_agent=UA)
            pg.goto(site["url"], wait_until="domcontentloaded", timeout=60000)
            try:
                pg.wait_for_selector(site.get("wait_for") or site.get("item") or "body", timeout=15000)
            except Exception:
                pass
            pg.wait_for_timeout(1500)
            html = pg.content()
            b.close()
        return html
    r = requests.get(site["url"], headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    return r.text


def pick(node, spec, base):
    if not spec:
        return None
    sel, _, attr = spec.partition("@")
    el = node.select_one(sel) if sel else node
    if el is None:
        return None
    val = el.get(attr) if attr else el.get_text(" ", strip=True)
    if val and attr in ("href", "src"):
        val = urljoin(base, val)
    return val or None


def scrape(site):
    soup = BeautifulSoup(fetch(site), "lxml")
    base, f = site["url"], site["fields"]
    list_mode = bool(site.get("item"))
    nodes = soup.select(site["item"]) if list_mode else [soup]
    items = []
    for n in nodes[: site.get("limit", 30)]:
        it = {k: pick(n, f.get(k), base) for k in FIELDS}
        if not (it["title"] or it["summary"]):
            continue
        it["title"] = it["title"] or site["title"]
        it["link"] = it["link"] or base
        key = it["link"] if list_mode and it["link"] != base else it["title"] + (it["summary"] or "")
        it["guid"] = hashlib.sha1(key.encode()).hexdigest()
        items.append(it)
    return items


def merge_state(site, items):
    p = STATE / f"{site['id']}.json"
    old = json.loads(p.read_text()) if p.exists() else []
    known = {i["guid"] for i in old}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    new = [dict(i, first_seen=now) for i in items if i["guid"] not in known]
    merged = (new + old)[: site.get("keep", 100)]
    p.write_text(json.dumps(merged, ensure_ascii=False, indent=1))
    return merged


def to_dt(s):
    try:
        d = dparser.parse(s)
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def write_feed(site, items, pages_base):
    fg = FeedGenerator()
    fg.id(site["url"])
    fg.title(site["title"])
    fg.link(href=site["url"], rel="alternate")
    fg.link(href=f"{pages_base}/feeds/{site['id']}.xml", rel="self")
    fg.description(site.get("description", site["title"]))
    for i in items:
        fe = fg.add_entry(order="append")
        fe.id(i["guid"])
        fe.title(i["title"])
        fe.link(href=i["link"])
        body = i.get("summary") or ""
        if i.get("image"):
            body = f'<img src="{i["image"]}"><br>{body}'
        fe.description(body)
        fe.pubDate(to_dt(i.get("date") or "") or dt.datetime.fromisoformat(i["first_seen"]))
    OUT.mkdir(parents=True, exist_ok=True)
    fg.rss_file(OUT / f"{site['id']}.xml", pretty=True)


def main():
    args = sys.argv[1:]
    test = "--test" in args
    only = [a for a in args if not a.startswith("--")]
    cfg = yaml.safe_load((ROOT / "sites.yml").read_text())
    pages_base = cfg.get("pages_base", "https://USER.github.io/REPO")
    STATE.mkdir(exist_ok=True)
    failed = 0
    for site in cfg["sites"]:
        if only and site["id"] not in only:
            continue
        try:
            items = scrape(site)
            if test:
                print(f"== {site['id']}: {len(items)} položek")
                for i in items[:5]:
                    print(" ", i["title"], "|", i["link"])
                continue
            if not items:
                raise RuntimeError("žádné položky – změnil se web/selektory?")
            write_feed(site, merge_state(site, items), pages_base)
            print(f"OK   {site['id']}: {len(items)} položek")
        except Exception as e:
            failed += 1
            print(f"FAIL {site['id']}: {e}", file=sys.stderr)
    sys.exit(1 if failed else 0)  # selhání → Actions pošle e-mail


if __name__ == "__main__":
    main()
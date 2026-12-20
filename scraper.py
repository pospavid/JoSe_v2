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
    if "charset" not in r.headers.get("content-type", "").lower():
        r.encoding = r.apparent_encoding  # bez hlavičky by requests hádalo latin-1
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
    for sel in site.get("remove", []):  # blokované prvky (jako filtry uBlocku)
        for el in soup.select(sel):
            el.decompose()
    base, f = site["url"], site["fields"]
    list_mode = bool(site.get("item"))
    nodes = soup.select(site["item"]) if list_mode else [soup]
    items = []
    for n in nodes[: site.get("limit", 30)]:
        it = {k: pick(n, f.get(k), base) for k in FIELDS}
        if not (it["title"] or it["summary"]):
            continue
        it["text"] = it["title"] or it["summary"]  # text z vybraného prvku
        it["title"] = it["title"] or site["title"]
        it["link"] = it["link"] or base
        key = it["link"] if list_mode and it["link"] != base else it["title"] + (it["summary"] or "")
        it["guid"] = hashlib.sha1(key.encode()).hexdigest()
        items.append(it)
    return items


def load_state(site):
    p = STATE / f"{site['id']}.json"
    return json.loads(p.read_text()) if p.exists() else []


def merge_state(site, items):
    old = load_state(site)
    known = {i["guid"] for i in old}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    new = [dict(i, first_seen=now) for i in items if i["guid"] not in known]
    merged = (new + old)[: site.get("keep", 100)]
    (STATE / f"{site['id']}.json").write_text(json.dumps(merged, ensure_ascii=False, indent=1))
    return merged


def to_dt(s):
    try:
        d = dparser.parse(s)
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def when(i):
    return to_dt(i.get("date") or "") or dt.datetime.fromisoformat(i["first_seen"])


def body_html(i, extra=""):
    body = i.get("summary") or ""
    if body == (i.get("text") or ""):
        body = ""  # nezdvojovat text, který už je v titulku
    if i.get("image"):
        body = f'<img src="{i["image"]}"><br>{body}'
    return body + extra


def write_feed(site, items, pages_base):
    """Volitelný samostatný feed jednoho webu (per_site_feeds: true)."""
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
        fe.description(body_html(i))
        fe.pubDate(when(i))
    OUT.mkdir(parents=True, exist_ok=True)
    fg.rss_file(OUT / f"{site['id']}.xml", pretty=True)


def write_combined(cfg, pages_base):
    """Jeden společný feed ze všech webů, titulek ve tvaru 'id: text'."""
    name = cfg.get("feed_file", "all")
    title = cfg.get("feed_title", "Sledované weby")
    entries = []
    for site in cfg["sites"]:  # ze state, takže selhaný web neztratí staré položky
        for i in load_state(site):
            entries.append((when(i), site, i))
    entries.sort(key=lambda e: e[0], reverse=True)

    fg = FeedGenerator()
    fg.id(f"{pages_base}/feeds/{name}.xml")
    fg.title(title)
    fg.link(href=pages_base, rel="alternate")
    fg.link(href=f"{pages_base}/feeds/{name}.xml", rel="self")
    fg.description(cfg.get("feed_description", title))
    for w, site, i in entries[: cfg.get("max_items", 300)]:
        text = i.get("text") or i["title"]
        fe = fg.add_entry(order="append")
        fe.id(f"{site['id']}:{i['guid']}")
        fe.title(f"{site['id']}: {text}")
        fe.link(href=i["link"])
        fe.description(body_html(i, f"<p><small>{site['title']}</small></p>"))
        fe.pubDate(w)
        fe.category(term=site["id"])
    OUT.mkdir(parents=True, exist_ok=True)
    fg.rss_file(OUT / f"{name}.xml", pretty=True)
    print(f"Společný feed: {min(len(entries), cfg.get('max_items', 300))} položek -> feeds/{name}.xml")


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
                    print("  ", f"{site['id']}: {i['text']}", "|", i["link"])
                continue
            if not items:
                raise RuntimeError("žádné položky – změnil se web/selektory?")
            merged = merge_state(site, items)
            if cfg.get("per_site_feeds"):
                write_feed(site, merged, pages_base)
            print(f"OK   {site['id']}: {len(items)} položek")
        except Exception as e:
            failed += 1
            print(f"FAIL {site['id']}: {e}", file=sys.stderr)
    if not test:
        write_combined(cfg, pages_base)
    sys.exit(1 if failed else 0)  # selhání -> Actions pošle e-mail


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Interaktivní výběr prvků na stránce -> YAML blok pro sites.yml.

Použití:  python pick_site.py "https://web.cz/novinky?a=1&b=2"   (URL vždy v uvozovkách, kvůli znaku &)
          nebo bez argumentu, URL se pak zeptá.
Vyžaduje: pip install playwright pyyaml (+ requirements.txt) a  playwright install chromium
"""
import json
import pathlib
import re
import sys
from urllib.parse import urlparse

import yaml
from playwright.sync_api import sync_playwright

from scraper import scrape

# Skript vložený do každé stránky: panel, zvýraznění, generování CSS selektorů.
JS = r"""
(() => {
if (window.top !== window || window.__picker) return;
window.__picker = true;

const STEPS = [
  ['item', 'Celá položka seznamu (karta, článek, řádek)'],
  ['title', 'Titulek'],
  ['link', 'Odkaz'],
  ['summary', 'Popis / perex'],
  ['date', 'Datum'],
  ['image', 'Obrázek'],
];
const res = {};
let step = 0, cand = null, candSel = null, clicked = null, root = null;
let items = [], matches = [], msg = '', info = '', done = false;
let mode = 'pick', allItems = [], bmatches = [], blocked = [];
let panel, hov, layer;

const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const okClass = c => /^[A-Za-z_][\w-]*$/.test(c) &&
  !/^(active|hover|focus|selected|open|opened|show|visible|is-|has-)/.test(c);
const seg = (el, cls = true) => {
  let s = el.tagName.toLowerCase();
  if (cls) for (const c of el.classList) if (okClass(c)) s += '.' + c;
  return s;
};
const nth = el => {
  const p = el.parentElement; if (!p) return '';
  const same = [...p.children].filter(x => x.tagName === el.tagName);
  return same.length > 1 ? `:nth-of-type(${same.indexOf(el) + 1})` : '';
};
const splitSel = s => { const i = s.lastIndexOf('@'); return i < 0 ? [s, ''] : [s.slice(0, i), s.slice(i + 1)]; };

// selektor celé položky: zkouší rozšiřovat o rodiče, dokud nesedí na >= 2 prvky
function itemSel(el) {
  const parts = [seg(el)];
  let cur = el;
  for (let i = 0; i < 4; i++) {
    const sel = parts.join(' > ');
    let m = [];
    try { m = [...document.querySelectorAll(sel)]; } catch (e) {}
    if (m.length >= 2 && m.includes(el) && (i > 0 || sel.includes('.'))) return sel;
    cur = cur.parentElement;
    if (!cur || cur === document.body) break;
    parts.unshift(seg(cur));
  }
  return seg(el) + nth(el);
}

// nejkratší selektor, který uvnitř root najde právě el
function fieldSel(el, r) {
  const path = [];
  for (let c = el; c && c !== r; c = c.parentElement) path.unshift(c);
  const q = s => { try { return r.querySelector(s); } catch (e) { return null; } };
  for (let k = 1; k <= path.length; k++)
    for (const cls of [true, false]) {
      const s = path.slice(-k).map(e => seg(e, cls)).join(' ');
      if (q(s) === el) return s;
    }
  const s = path.map(e => seg(e, true) + nth(e)).join(' > ');
  return q(s) === el ? s : null;
}

function resolve(key, el, r) {
  let t = el, attr = '';
  if (key === 'link') {
    t = el.closest('a[href]') || el.querySelector('a[href]');
    if (!t) return null; attr = 'href';
  } else if (key === 'image') {
    t = el.tagName === 'IMG' ? el : el.querySelector('img');
    if (!t) return null; attr = 'src';
  } else if (key === 'date' && el.tagName === 'TIME' && el.hasAttribute('datetime')) {
    attr = 'datetime';
  }
  if (t !== r && !r.contains(t)) return null;
  if (t === r) return attr ? '@' + attr : null;
  const s = fieldSel(t, r);
  return s ? s + (attr ? '@' + attr : '') : null;
}

// kliknutí do jiné položky přepočítá na odpovídající prvek v referenční položce
function toRef(el) {
  if (root.contains(el)) return el;
  const it = items.find(i => i.contains(el));
  if (!it) return null;
  const path = [];
  for (let c = el; c !== it; c = c.parentElement)
    path.unshift(Array.prototype.indexOf.call(c.parentElement.children, c));
  let t = root;
  for (const i of path) t = t && t.children[i];
  return t || null;
}

const qaOutside = sel => {
  try { return [...document.querySelectorAll(sel)].filter(e => !e.closest('#__pk')); } catch (e) { return []; }
};
const isBlockedEl = el => blocked.some(b => b.els.some(x => x.el === el || x.el.contains(el)));
const recomputeItems = () => { items = allItems.filter(i => !isBlockedEl(i)); };

// selektor pro blokování (jako kosmetický filtr uBlocku): #id, nebo tag.třída, případně s rodiči
function blockSel(el) {
  if (el.id && /^[A-Za-z][\w-]*$/.test(el.id) && qaOutside('#' + el.id).length === 1) return '#' + el.id;
  const parts = [seg(el)];
  let cur = el;
  for (let i = 0; i < 4; i++) {
    const sel = parts.join(' > ');
    if (sel.includes('.') && qaOutside(sel).includes(el)) return sel;
    cur = cur.parentElement;
    if (!cur || cur === document.documentElement) break;
    parts.unshift(seg(cur));
  }
  const path = [];
  for (let c = el; c && c !== document.documentElement; c = c.parentElement) path.unshift(seg(c) + nth(c));
  return path.join(' > ');
}

function mark(el, color, w) {
  const r = el.getBoundingClientRect();
  const d = document.createElement('div');
  d.style.cssText = `position:absolute;pointer-events:none;box-sizing:border-box;z-index:2147483646;` +
    `border:${w}px solid ${color};left:${r.left + scrollX}px;top:${r.top + scrollY}px;` +
    `width:${r.width}px;height:${r.height}px`;
  layer.appendChild(d);
}

function compute() {
  candSel = null; info = ''; msg = ''; bmatches = [];
  if (!cand) return;
  if (mode === 'block') {
    candSel = blockSel(cand);
    bmatches = qaOutside(candSel);
    info = `${bmatches.length}× <code>${esc(candSel)}</code>`;
    if (bmatches.length > 15) msg = 'Hodně shod, zkontroluj, že chceš skrýt všechny.';
    return;
  }
  if (step === 0) {
    candSel = itemSel(cand);
    matches = qaOutside(candSel).filter(m => !isBlockedEl(m));
    info = `${matches.length}× <code>${esc(candSel)}</code>`;
    if (matches.length < 2) msg = 'Selektor sedí jen na 1 prvek. Zkus ▲ nadřazený.';
  } else {
    candSel = resolve(STEPS[step][0], cand, root);
    if (!candSel) { msg = 'Tohle nejde použít (u odkazu/obrázku klikni na prvek, který ho obsahuje).'; return; }
    const [sel, attr] = splitSel(candSel);
    const roots = items.length ? items : [root];
    const hit = roots.filter(n => { try { return sel ? n.querySelector(sel) : true; } catch (e) { return false; } }).length;
    let node = null; try { node = sel ? root.querySelector(sel) : root; } catch (e) {}
    const raw = node ? (attr ? node.getAttribute(attr) : node.textContent) || '' : '';
    const v = raw.trim().replace(/\s+/g, ' ').slice(0, 80);
    info = `<code>${esc(candSel)}</code><br>nalezeno u ${hit}/${roots.length} položek<br>hodnota: <i>${esc(v)}</i>`;
    if (hit < roots.length) msg = 'Nesedí na všechny položky, zkus ▲ nebo jiný prvek.';
  }
}

const blockedList = () => blocked.map((b, i) =>
  `<div class=g>🚫 <code>${esc(b.sel)}</code> (${b.els.length}×) <button data-a=undo data-i=${i}>✕</button></div>`).join('');

function renderBlock() {
  panel.innerHTML =
    `<b>🚫 Blokování prvků</b>` +
    `<div class=h>Klikni na prvek, který má scraper ignorovat (reklama, cookie lišta, promo). Červeně jsou všechny shody.</div>` +
    `<div class=i>${info || '<i>zatím nic nevybráno</i>'}</div>` +
    (msg ? `<div class=w>${esc(msg)}</div>` : '') +
    `<div class=b><button data-a=up>▲ nadřazený</button><button data-a=down>▼ vnořený</button>` +
    `<button data-a=ban ${candSel && bmatches.length ? '' : 'disabled'}>🚫 Zablokovat</button>` +
    `<button data-a=mode>↩ Zpět k výběru</button><button data-a=move>⇄</button></div>${blockedList()}`;
}

function render() {
  if (mode === 'block') return renderBlock();
  const [, label] = STEPS[step];
  const got = Object.entries(res).map(([k, v]) => `<div class=g>✓ ${k}: <code>${esc(v)}</code></div>`).join('');
  panel.innerHTML =
    `<b>Krok ${step + 1}/${STEPS.length}: ${label}</b>` +
    `<div class=h>${step === 0
      ? 'Klikni na jednu celou položku, pak ▲/▼ uprav rozsah (zeleně jsou všechny shody).'
      : 'Klikni na prvek uvnitř zeleně označené položky.'}</div>` +
    `<div class=i>${info || '<i>zatím nic nevybráno</i>'}</div>` +
    (msg ? `<div class=w>${esc(msg)}</div>` : '') +
    `<div class=b>` +
    `<button data-a=up>▲ nadřazený</button><button data-a=down>▼ vnořený</button>` +
    `<button data-a=ok ${candSel ? '' : 'disabled'}>✓ Potvrdit</button>` +
    `<button data-a=skip>${step === 0 ? 'Bez seznamu (jeden prvek)' : 'Přeskočit'}</button>` +
    (step > 0 ? `<button data-a=back>↶ Zpět</button><button data-a=done>Hotovo</button>` : '') +
    `<button data-a=mode>🚫 Blokovat prvky</button><button data-a=move>⇄</button></div>${got}${blockedList()}`;
}

function refresh() {
  layer.innerHTML = '';
  if (mode === 'block') bmatches.forEach(i => mark(i, '#d33', 2));
  else (step === 0 ? matches : items).forEach(i => mark(i, '#2a9d3f', 2));
  if (cand) mark(cand, '#1a6dff', 3);
  render();
}

function finish() {
  done = true;
  const { item, ...fields } = res;
  window.pickerFinish(JSON.stringify({ item: item || null, fields, remove: blocked.map(b => b.sel), title: document.title }));
  layer.innerHTML = ''; hov.style.display = 'none';
  panel.innerHTML = '<b>Hotovo ✓</b><div class=h>Vrať se do terminálu.</div>';
}

function act(a, idx) {
  if (a === 'up') {
    const lim = (mode === 'block' || step === 0) ? document.body : root;
    if (cand && cand.parentElement && cand !== lim) cand = cand.parentElement;
  } else if (a === 'down') {
    const c = cand && [...cand.children].find(x => x.contains(clicked));
    if (c) cand = c;
  } else if (a === 'ok') {
    if (!candSel) return;
    res[STEPS[step][0]] = candSel;
    if (step === 0) { root = cand; allItems = matches.slice(); items = matches.slice(); }
    cand = null; clicked = null; step++;
    if (step >= STEPS.length) return finish();
  } else if (a === 'skip') {
    if (step === 0) { root = document.documentElement; items = []; }
    cand = null; step++;
    if (step >= STEPS.length) return finish();
  } else if (a === 'back') {
    step--; delete res[STEPS[step][0]];
    if (step === 0) { root = null; items = []; allItems = []; matches = []; }
    cand = null;
  } else if (a === 'done') {
    return finish();
  } else if (a === 'mode') {
    mode = mode === 'block' ? 'pick' : 'block'; cand = null; clicked = null;
  } else if (a === 'ban') {
    if (!candSel || !bmatches.length) return;
    const els = bmatches.map(el => ({ el, prev: el.style.getPropertyValue('display'), pri: el.style.getPropertyPriority('display') }));
    els.forEach(x => x.el.style.setProperty('display', 'none', 'important'));
    blocked.push({ sel: candSel, els });
    cand = null; clicked = null; recomputeItems();
  } else if (a === 'undo') {
    const b = blocked[idx]; if (!b) return;
    b.els.forEach(x => x.prev ? x.el.style.setProperty('display', x.prev, x.pri) : x.el.style.removeProperty('display'));
    blocked.splice(idx, 1); recomputeItems();
  } else if (a === 'move') {
    const left = panel.style.left === '12px';
    panel.style.left = left ? 'auto' : '12px';
    panel.style.right = left ? '12px' : 'auto';
    return;
  }
  compute(); refresh();
}

function init() {
  const st = document.createElement('style');
  st.textContent =
    '#__pk{position:fixed;right:12px;bottom:12px;width:340px;max-height:80vh;overflow:auto;z-index:2147483647;' +
    'background:#fff;color:#111;font:13px/1.4 system-ui,sans-serif;border:2px solid #1a6dff;border-radius:8px;' +
    'padding:10px;box-shadow:0 4px 20px rgba(0,0,0,.35)}' +
    '#__pk .h{color:#555;margin:4px 0}#__pk .i{background:#f3f5f9;padding:6px;border-radius:4px;word-break:break-all}' +
    '#__pk .w{color:#b25b00;margin-top:4px}#__pk .g{font-size:12px;color:#2a7a3b;word-break:break-all;margin-top:3px}' +
    '#__pk .b{display:flex;flex-wrap:wrap;gap:4px;margin:8px 0}' +
    '#__pk button{font:12px system-ui;padding:4px 8px;border:1px solid #888;border-radius:4px;background:#fff;color:#111;cursor:pointer}' +
    '#__pk button[data-a=ok]{background:#1a6dff;color:#fff;border-color:#1a6dff}' +
    '#__pk button[data-a=ban]{background:#d33;color:#fff;border-color:#d33}' +
    '#__pk button:disabled{opacity:.4;cursor:default}#__pk code{font:12px monospace}';
  panel = document.createElement('div'); panel.id = '__pk';
  hov = document.createElement('div');
  hov.style.cssText = 'position:fixed;display:none;pointer-events:none;z-index:2147483645;box-sizing:border-box;' +
    'border:2px dashed #ff8c00;background:rgba(255,140,0,.12)';
  layer = document.createElement('div');
  layer.style.cssText = 'position:absolute;left:0;top:0;width:0;height:0;pointer-events:none';
  document.documentElement.append(st, layer, hov, panel);
  panel.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (b && b.dataset.a && !done) act(b.dataset.a, +b.dataset.i);
  });
  compute(); refresh();
}

const inUI = e => e.target.closest && e.target.closest('#__pk');
document.addEventListener('mousemove', e => {
  if (done || !hov) return;
  if (inUI(e)) { hov.style.display = 'none'; return; }
  const r = e.target.getBoundingClientRect();
  Object.assign(hov.style, { display: 'block', left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
}, true);
for (const t of ['mousedown', 'mouseup', 'pointerdown', 'pointerup'])
  document.addEventListener(t, e => { if (!done && !inUI(e)) e.stopPropagation(); }, true);
document.addEventListener('click', e => {
  if (done || inUI(e)) return;
  e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
  let el = e.target;
  if (mode === 'pick' && step > 0) {
    el = toRef(el);
    if (!el) { msg = 'Klikni dovnitř zeleně označené položky.'; render(); return; }
  }
  clicked = cand = el; compute(); refresh();
}, true);

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
})();
"""


def run_browser(url):
    out = {}
    with sync_playwright() as p:
        br = p.chromium.launch(headless=False)
        ctx = br.new_context(viewport={"width": 1280, "height": 900})
        ctx.expose_function("pickerFinish", lambda s: out.update(json.loads(s)))
        ctx.add_init_script(JS)
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        try:
            while not out:
                page.wait_for_timeout(300)
        except Exception:
            pass  # okno zavřeno
        try:
            br.close()
        except Exception:
            pass
    return out


def verify(site):
    """Zkusí scraper bez prohlížeče; když nic nenajde, přepne na render: true."""
    for render in (False, True):
        s = {**site, "render": True} if render else dict(site)
        try:
            items = scrape(s)
        except Exception:
            items = []
        if items:
            return s, items
    return {**site, "render": True}, []


def main():
    url = (sys.argv[1] if len(sys.argv) > 1 else input("URL: ")).strip().strip("\"'")
    print("Otevírám prohlížeč, vybírej prvky v panelu v rohu stránky…")
    r = run_browser(url)
    if not r:
        sys.exit("Zrušeno.")
    fields = r["fields"]
    if not (fields.get("title") or fields.get("summary")):
        sys.exit("Chybí titulek i popis, není co uložit.")

    host = (urlparse(url).hostname or "site").lower().removeprefix("www.")
    default_id = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
    sid = input(f"id [{default_id}]: ").strip() or default_id
    title = input(f"Název feedu [{r['title']}]: ").strip() or r["title"]

    site = {"id": sid, "title": title, "url": url}
    if r.get("remove"):
        site["remove"] = r["remove"]
    if r.get("item"):
        site["item"] = r["item"]
    site["fields"] = fields

    print("Ověřuji selektory scraperem…")
    site, items = verify(site)
    if not items:
        print("VAROVÁNÍ: scraper s těmito selektory nic nenašel (ani s renderem).")
    else:
        print(f"Nalezeno {len(items)} položek" + (" (nutný render: true)" if site.get("render") else "") + ":")
        for i in items[:5]:
            print("  •", (i["title"] or "")[:70], "|", i["link"])

    snippet = yaml.dump([site], allow_unicode=True, sort_keys=False)
    print("\n--- vlož do sites.yml pod 'sites:' ---\n" + snippet)
    if input("Přidat rovnou do sites.yml? (přepíše formátování a komentáře) [y/N] ").lower() == "y":
        p = pathlib.Path("sites.yml")
        cfg = yaml.safe_load(p.read_text()) if p.exists() else {"sites": []}
        cfg.setdefault("sites", []).append(site)
        p.write_text(yaml.dump(cfg, allow_unicode=True, sort_keys=False))
        print("Přidáno.")


if __name__ == "__main__":
    main()

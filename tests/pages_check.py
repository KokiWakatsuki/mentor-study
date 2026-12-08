"""
ページ側の確認．講義資料の全部の回（?preview 付き）と一覧を，よくある画面の幅で開いて調べる．

  ・コンソールのエラー
  ・読み込めないファイル（画像・CSS・JS など）
  ・横にはみ出す要素（ページの横スクロール，画面の右端より外の要素）
  ・文字の重なり（見えている文字どうしの矩形が重なる．意図した重ねは OVERLAP_IGNORE で除外）
  ・動き：予想のボタン，「次へ」を最後まで，つまみ，確認済のチェック → 完了の欄，
          練習問題（解答例 → 全部 ○，わざと違うコード → × が出る）

各回・各幅のページ全体の写真と結果の表を tests/out/<ブラウザ>/ に，
ブラウザごとの表をまとめたものを tests/out/report.md に保存する．
1つでも × なら終了コード 1．

実行：python3 tests/pages_check.py [--browser chromium|msedge] [--pages 03 04] [--widths 1366x768]
"""

import argparse
import functools
import http.server
import os
import re
import sys
import threading
import time

from playwright.sync_api import sync_playwright


# ============================================================
# 設定
# ============================================================

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 講義資料のフォルダ
OUT_DIR = os.path.join(ROOT, "tests", "out")
PAGES = ["index", "02", "04", "05", "06", "07", "08", "09", "10", "11", "12"]  # 03 は第4回へ案内するだけのページ
# Windows のノート PC でよくある大きさと，表示倍率 125% の実効幅（1920×1080 → 1536×864）
VIEWPORTS = ["1366x768", "1280x720", "1536x864", "1920x1080"]

# 文字の重なりを調べないもの（意図して重ねている部品）
OVERLAP_IGNORE = [
    ".bubble",       # 用語の吹き出し（tip.js）
    ".confetti",     # 完了の紙吹雪
    ".envelope",     # 第2回 ⑨ の動く封筒
    ".ed-find",      # 第4回 VS Code の検索の窓（エディターの上に重ねて見せる）
]

LOAD_TIMEOUT = 60_000        # ページの読み込み（ミリ秒）
JUDGE_TIMEOUT = 180_000      # 練習問題の1回の判定．初回は Pyodide をネットから読むので長め
SCENE_WAIT = 4_500           # 第2回 ⑨ の1場面の動きが終わるまで


# ============================================================
# ページの中で動かす JavaScript
# ============================================================

# 画面の右端より外へ出ている要素（はみ出し）を探す
JS_OVERFLOW = r"""
() => {
  const width = document.documentElement.clientWidth;
  const clips = (e) => { const s = getComputedStyle(e); return s.overflowX !== "visible"; };
  const found = [];
  for (const el of document.body.querySelectorAll("*")) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0 || r.right <= width + 1) continue;
    const s = getComputedStyle(el);
    if (s.visibility === "hidden" || s.display === "none" || s.position === "fixed") continue;
    // 途中の箱で切り取られていれば（横スクロールの枠など），はみ出しではない
    let clipped = false;
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      if (clips(p) && p.getBoundingClientRect().right <= width + 1) { clipped = true; break; }
    }
    if (clipped) continue;
    // 親もはみ出しているなら，親だけを報告する
    const parent = el.parentElement;
    if (parent && parent !== document.body && parent.getBoundingClientRect().right > width + 1) continue;
    found.push({ name: describe(el), right: Math.round(r.right), y: Math.round(r.top + scrollY) });
  }
  return {
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: width,
    elements: found.slice(0, 8),
  };

  function describe(el) {
    let name = el.tagName.toLowerCase();
    if (el.id) name += "#" + el.id;
    if (el.classList.length) name += "." + [...el.classList].join(".");
    const text = (el.innerText || el.getAttribute("alt") || "").trim().replace(/\s+/g, " ").slice(0, 24);
    return text ? `${name}「${text}」` : name;
  }
}
"""

# 見えている文字（テキストの行の矩形）どうしの重なりを探す
JS_OVERLAP = r"""
(ignore) => {
  const ignoreSelector = ignore.join(",");
  const visibleCache = new Map();
  const clipCache = new Map();

  function isVisible(el) {
    if (visibleCache.has(el)) return visibleCache.get(el);
    let result = true;
    const s = getComputedStyle(el);
    if (s.display === "none" || s.visibility !== "visible" || parseFloat(s.opacity) === 0) result = false;
    else if (el.parentElement && el.parentElement !== document.documentElement) result = isVisible(el.parentElement);
    visibleCache.set(el, result);
    return result;
  }

  // 祖先の overflow で切り取られる範囲（ページの座標）
  function clipBox(el) {
    if (clipCache.has(el)) return clipCache.get(el);
    let box = { l: -Infinity, t: -Infinity, r: Infinity, b: Infinity };
    if (el.parentElement && el !== document.body) box = { ...clipBox(el.parentElement) };
    if (el !== document.body && el !== document.documentElement) {
      const s = getComputedStyle(el);
      const c = el.getBoundingClientRect();
      if (s.overflowX !== "visible") { box.l = Math.max(box.l, c.left + scrollX); box.r = Math.min(box.r, c.right + scrollX); }
      if (s.overflowY !== "visible") { box.t = Math.max(box.t, c.top + scrollY); box.b = Math.min(box.b, c.bottom + scrollY); }
    }
    clipCache.set(el, box);
    return box;
  }

  const items = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!node.nodeValue.trim()) continue;
    const el = node.parentElement;
    if (!el || el.closest("script, style, noscript, textarea, option, svg")) continue;
    if (ignoreSelector && el.closest(ignoreSelector)) continue;
    if (!isVisible(el)) continue;
    const clip = clipBox(el);
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      const box = {
        l: Math.max(r.left + scrollX, clip.l), r: Math.min(r.right + scrollX, clip.r),
        t: Math.max(r.top + scrollY, clip.t), b: Math.min(r.bottom + scrollY, clip.b),
      };
      if (box.r - box.l < 1 || box.b - box.t < 1) continue;
      items.push({ el, node, box });
    }
  }

  items.sort((a, b) => a.box.t - b.box.t);
  const pairs = new Map();
  for (let i = 0; i < items.length; i++) {
    const a = items[i];
    for (let j = i + 1; j < items.length && items[j].box.t < a.box.b; j++) {
      const b = items[j];
      if (a.node === b.node) continue;
      const w = Math.min(a.box.r, b.box.r) - Math.max(a.box.l, b.box.l);
      const h = Math.min(a.box.b, b.box.b) - Math.max(a.box.t, b.box.t);
      // 隣どうしの字の境目・行の高さの小さなはみ出しは数えない
      const minHeight = Math.min(a.box.b - a.box.t, b.box.b - b.box.t);
      if (w <= 2 || h <= Math.max(3, minHeight * 0.3)) continue;
      const key = describe(a.el) + " × " + describe(b.el);
      if (!pairs.has(key)) {
        pairs.set(key, {
          a: describe(a.el) + "「" + snippet(a.node) + "」",
          b: describe(b.el) + "「" + snippet(b.node) + "」",
          x: Math.round(Math.max(a.box.l, b.box.l)), y: Math.round(Math.max(a.box.t, b.box.t)),
        });
      }
    }
  }
  return [...pairs.values()];

  function describe(el) {
    let name = el.tagName.toLowerCase();
    if (el.id) name += "#" + el.id;
    if (el.classList.length) name += "." + [...el.classList].join(".");
    const parent = el.parentElement;
    if (parent && parent !== document.body && parent.classList.length) name = "." + parent.classList[0] + " > " + name;
    return name;
  }
  function snippet(node) {
    return node.nodeValue.trim().replace(/\s+/g, " ").slice(0, 16);
  }
}
"""

# 読み込めなかった画像（<img> の中身が空）
JS_BROKEN_IMAGES = r"""
() => [...document.images]
  .filter((img) => img.complete && img.naturalWidth === 0 && img.getAttribute("src"))
  .map((img) => img.currentSrc || img.src)
"""

# 練習問題の「解答例」のコードを取り出す
JS_SOLUTION = r"""
(box) => {
  for (let e = box.nextElementSibling; e && !e.matches(".judge, h3"); e = e.nextElementSibling) {
    const summary = e.tagName === "DETAILS" ? e.querySelector("summary") : null;
    if (summary && summary.textContent.trim() === "解答例") {
      return [...e.querySelectorAll(".code .line")].map((line) => line.textContent).join("\n");
    }
  }
  return null;
}
"""


# ============================================================
# 配信（python3 -m http.server と同じ）
# ============================================================

class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def start_server():
    handler = functools.partial(QuietHandler, directory=ROOT)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


# ============================================================
# 1つのページ・1つの幅を調べる
# ============================================================

class Result:
    """1つのページ・1つの幅の結果．項目ごとに問題の一覧を持つ（空なら ○）．"""
    ITEMS = ["コンソール", "読み込み", "はみ出し", "重なり", "動き", "判定"]

    def __init__(self, page, viewport):
        self.page = page
        self.viewport = viewport
        self.problems = {item: [] for item in self.ITEMS}
        self.notes = {item: [] for item in self.ITEMS}   # ○ のときの中身（何を確かめたか）
        self.skipped = set()
        self.screenshot = ""

    def mark(self, item):
        if item in self.skipped:
            return "—"
        return "○" if not self.problems[item] else f"×{len(self.problems[item])}"

    def ok(self):
        return all(not problems for problems in self.problems.values())


def is_browser_own(url):
    """ブラウザが自分から取りに行くもの（ページは読み込んでいない）．Edge は favicon.ico を探す．"""
    return url.split("?")[0].endswith("/favicon.ico")


def page_url(base, name):
    return f"{base}/?preview" if name == "index" else f"{base}/{name}/?preview"


def check_one(context, base, name, viewport, run_judge, out_dir):
    width, height = (int(v) for v in viewport.split("x"))
    result = Result(name, viewport)
    page = context.new_page()
    page.set_viewport_size({"width": width, "height": height})

    # 失敗の記録
    def on_console(message):
        if message.type == "error":
            location = message.location.get("url", "") if message.location else ""
            if is_browser_own(location):
                return
            result.problems["コンソール"].append(f"{message.text[:160]} {location}".strip())

    def on_page_error(error):
        result.problems["コンソール"].append(f"例外：{str(error)[:160]}")

    def on_failed(request):
        if is_browser_own(request.url):
            return
        result.problems["読み込み"].append(f"{request.resource_type} {request.url}（{request.failure}）")

    def on_response(response):
        if response.status >= 400 and not is_browser_own(response.url):
            result.problems["読み込み"].append(f"{response.request.resource_type} {response.url}（{response.status}）")

    page.on("console", on_console)
    page.on("pageerror", on_page_error)
    page.on("requestfailed", on_failed)
    page.on("response", on_response)

    try:
        page.goto(page_url(base, name), wait_until="load", timeout=LOAD_TIMEOUT)
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass   # 外の画像が遅いだけなら，そのまま進める
        scroll_through(page)

        if page.title().startswith("準備中"):
            result.problems["動き"].append("?preview でも「準備中」になった")

        check_actions(page, result)
        if run_judge and page.locator(".judge").count():
            check_judges(page, result)
        else:
            result.skipped.add("判定")

        # 隠れている中身も見えるようにしてから，形を調べて写真を撮る
        page.evaluate("() => document.querySelectorAll('details').forEach((d) => { d.open = true; })")
        page.mouse.move(0, 0)
        page.keyboard.press("Escape")
        page.wait_for_timeout(2_000)   # 紙吹雪（1.4秒）が消えるまで
        page.evaluate("() => window.scrollTo(0, 0)")
        check_layout(page, result)
        for src in page.evaluate(JS_BROKEN_IMAGES):
            result.problems["読み込み"].append(f"img {src}（表示できない）")

        path = os.path.join(out_dir, f"{name}_{viewport}.png")
        page.screenshot(path=path, full_page=True)
        result.screenshot = os.path.relpath(path, ROOT)
    except Exception as error:
        result.problems["動き"].append(f"途中で止まった：{type(error).__name__}: {str(error)[:200]}")
    finally:
        page.close()

    # 同じ失敗が何度も出るときは1つにまとめる
    for item in Result.ITEMS:
        result.problems[item] = list(dict.fromkeys(result.problems[item]))
    return result


def scroll_through(page):
    """下まで少しずつ送り，遅れて読み込む画像も読み込ませる．"""
    height = page.evaluate("() => document.documentElement.scrollHeight")
    step = page.viewport_size["height"]
    for y in range(0, height, step):
        page.evaluate(f"() => window.scrollTo(0, {y})")
        page.wait_for_timeout(60)
    page.evaluate("() => window.scrollTo(0, 0)")


def check_layout(page, result):
    overflow = page.evaluate(JS_OVERFLOW)
    if overflow["scrollWidth"] > overflow["clientWidth"]:
        result.problems["はみ出し"].append(
            f"ページに横スクロール（幅 {overflow['clientWidth']} に対して {overflow['scrollWidth']}）")
    for element in overflow["elements"]:
        result.problems["はみ出し"].append(f"{element['name']} が右端 {element['right']}px まで（y={element['y']}）")

    for pair in page.evaluate(JS_OVERLAP, OVERLAP_IGNORE):
        result.problems["重なり"].append(f"{pair['a']} と {pair['b']}（x={pair['x']}, y={pair['y']}）")


def check_actions(page, result):
    notes = result.notes["動き"]
    problems = result.problems["動き"]

    # 予想：選択肢を順に押す → 答えが出る．最後に正解を押す → 正解の印
    boxes = page.locator(".predict")
    for i in range(boxes.count()):
        box = boxes.nth(i)
        options = box.locator(".predict-options button")
        for j in range(options.count()):
            options.nth(j).click()
            if not box.locator(".predict-answer").is_visible():
                problems.append(f"予想{i + 1}：選択肢{j + 1}を押しても答えが出ない")
                break
        right = box.locator(".predict-options button[data-right]")
        if right.count() == 1:
            right.click()
            if "is-right" not in (right.get_attribute("class") or ""):
                problems.append(f"予想{i + 1}：正解を押しても正解の印が付かない")
        elif right.count() == 0:
            problems.append(f"予想{i + 1}：正解（data-right）の選択肢がない")
    if boxes.count():
        notes.append(f"予想 {boxes.count()} 問")

    # 「次へ」：コードを追う（.trace）
    traces = page.locator(".trace")
    for i in range(traces.count()):
        trace = traces.nth(i)
        steps = trace.evaluate("(t) => JSON.parse(t.querySelector('.trace-steps').textContent).length")
        next_button = trace.locator(".trace-next")
        clicks = press_until_disabled(next_button, steps + 5, 50)
        count = trace.locator(".trace-count").inner_text().strip()
        if count != f"{steps} / {steps}":
            problems.append(f"コードを追う{i + 1}：最後まで進めない（{count}）")
        else:
            notes.append(f"コードを追う{i + 1}：{clicks} 回で {count}")

    # 「次へ」：第2回 ⑨ の場面
    scene_next = page.locator("#scene-next")
    if scene_next.count():
        clicks = press_until_disabled(scene_next, 20, SCENE_WAIT)
        count = page.locator("#scene-count").inner_text().strip()
        if not re.fullmatch(r"(\d+) / \1", count):
            problems.append(f"⑨ の場面：最後まで進めない（{count}）")
        else:
            notes.append(f"⑨ の場面：{clicks} 回で {count}")

    # つまみ：基準の下と上で，札が「低温」「正常」に変わる
    sliders = page.locator(".slide-try")
    for i in range(sliders.count()):
        slider = sliders.nth(i)
        badges = slider.evaluate(r"""(box) => {
          const input = box.querySelector("input[type=range]");
          const seen = [];
          for (const value of [input.min, input.max]) {
            input.value = value;
            input.dispatchEvent(new Event("input"));
            seen.push([...box.querySelectorAll(".hc-badge")].map((b) => b.textContent).join(","));
          }
          return seen;
        }""")
        if not ("低温" in badges[0] and "正常" in badges[1]):
            problems.append(f"つまみ{i + 1}：札が切り替わらない（{badges}）")
        else:
            notes.append(f"つまみ{i + 1}：低温↔正常")

    # 確認済のチェックを全部押す → 完了の欄が出る
    checks = page.locator(".check input")
    if checks.count():
        page.evaluate("() => document.querySelectorAll('.check input').forEach((c) => { if (!c.checked) c.click(); })")
        if not page.locator("#finish").is_visible():
            problems.append(f"確認済を全部（{checks.count()}）押しても完了の欄が出ない")
        else:
            notes.append(f"確認済 {checks.count()} → 完了の欄")


def press_until_disabled(button, limit, wait):
    clicks = 0
    while clicks < limit and button.is_enabled():
        button.click()
        clicks += 1
        button.page.wait_for_timeout(wait)
    return clicks


# ============================================================
# 練習問題
# ============================================================

def code_lines(text):
    """コメントと空行を除いたコードの行．"""
    lines = []
    for line in text.splitlines():
        line = line.split("#")[0].rstrip()
        if line.strip():
            lines.append(line)
    return lines


def full_answer(starter, solution):
    """解答例が入力の行から書いてあればそのまま，続きだけなら用意済みの行の後ろに足す．"""
    if code_lines(solution)[:1] == code_lines(starter)[:1]:
        return solution
    return starter.rstrip() + "\n" + solution


def wrong_answer(code):
    """わざと違うコードにする．比較があれば逆にし，なければ余計な出力を足す．"""
    if "<" in code or ">" in code:
        return code.translate(str.maketrans("<>", "><")), "比較を逆に"
    if "==" in code:
        return code.replace("==", "!="), "== を != に"
    return code + '\nprint("違う出力")', "余計な print を追加"


def run_judge(box, code):
    box.locator("textarea").fill(code)
    box.locator(".judge-run").click()
    box.page.wait_for_function(
        "(box) => !box.querySelector('.judge-run').disabled && !box.querySelector('.judge-result').hidden",
        arg=box.element_handle(), timeout=JUDGE_TIMEOUT)
    marks = box.locator(".judge-result td.mark-pass, .judge-result td.mark-fail").all_inner_texts()
    summary = box.locator(".judge-summary").inner_text().strip()
    error = box.locator(".judge-error pre").all_inner_texts()
    return marks, summary, error


def check_judges(page, result):
    boxes = page.locator(".judge")
    for i in range(boxes.count()):
        box = boxes.nth(i)
        judge_id = box.get_attribute("data-id")
        solution = box.evaluate(JS_SOLUTION)
        if not solution:
            result.problems["判定"].append(f"{judge_id}：解答例が見つからない")
            continue
        starter = box.evaluate("(box) => box.querySelector('.starter').textContent.replace(/^\\n/, '')")
        code = full_answer(starter, solution)

        marks, summary, error = run_judge(box, code)
        if marks and all(mark == "○" for mark in marks) and "全問正解" in summary:
            result.notes["判定"].append(f"{judge_id}：解答例 {''.join(marks)}")
        else:
            result.problems["判定"].append(f"{judge_id}：解答例が全部 ○ にならない（{''.join(marks)} {summary} {' '.join(error)[:120]}）")

        wrong, how = wrong_answer(code)
        marks, summary, error = run_judge(box, wrong)
        if "×" in marks:
            result.notes["判定"].append(f"{judge_id}：{how} {''.join(marks)}")
        else:
            result.problems["判定"].append(f"{judge_id}：{how}でも × が出ない（{''.join(marks)} {summary}）")


# ============================================================
# 報告
# ============================================================

def write_report(results, browser, out_dir):
    viewports = list(dict.fromkeys(r.viewport for r in results))
    lines = [f"# ページ側の確認（{browser}）", ""]
    lines.append("| 回 | 幅 | " + " | ".join(Result.ITEMS) + " |")
    lines.append("|---|---|" + "---|" * len(Result.ITEMS))
    for r in results:
        lines.append(f"| {r.page} | {r.viewport} | " + " | ".join(r.mark(item) for item in Result.ITEMS) + " |")
    lines += ["", "○＝問題なし，×n＝問題 n 件，—＝調べていない（判定は練習問題のある回の最初の幅だけ）", ""]

    lines += ["## × の中身", ""]
    any_problem = False
    for r in results:
        for item in Result.ITEMS:
            for problem in r.problems[item]:
                any_problem = True
                lines.append(f"- {r.page} {r.viewport} {item}：{problem}")
        if not r.ok():
            lines.append(f"  - 写真：`{r.screenshot}`")
    if not any_problem:
        lines.append("なし")

    lines += ["", "## 確かめた動き", ""]
    for r in results:
        notes = r.notes["動き"] + r.notes["判定"]
        if notes and r.viewport == viewports[0]:
            lines.append(f"- {r.page}：" + "，".join(notes))

    text = "\n".join(lines) + "\n"
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as file:
        file.write(text)
    print("\n" + text)

    # ブラウザごとの結果を tests/out/report.md に1つにまとめる
    parts = []
    for name in sorted(os.listdir(OUT_DIR)):
        path = os.path.join(OUT_DIR, name, "report.md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as file:
                parts.append(file.read())
    with open(os.path.join(OUT_DIR, "report.md"), "w", encoding="utf-8") as file:
        file.write("\n".join(parts))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser", default="chromium", choices=["chromium", "msedge", "chrome"],
                        help="chromium＝Playwright の Chromium，msedge・chrome＝PC に入っている Edge・Chrome")
    parser.add_argument("--pages", nargs="*", default=PAGES, help="調べる回（index は一覧）")
    parser.add_argument("--widths", nargs="*", default=VIEWPORTS, help="画面の大きさ（例：1366x768）")
    parser.add_argument("--base-url", help="配信先（省略時はこのフォルダをその場で配信）")
    parser.add_argument("--headed", action="store_true", help="ブラウザの画面を出す")
    options = parser.parse_args()

    out_dir = os.path.join(OUT_DIR, options.browser)
    os.makedirs(out_dir, exist_ok=True)
    server = None
    base = options.base_url
    if not base:
        server, base = start_server()
    print(f"配信：{base}　ブラウザ：{options.browser}", flush=True)

    results = []
    with sync_playwright() as playwright:
        channel = None if options.browser == "chromium" else options.browser
        browser = playwright.chromium.launch(channel=channel, headless=not options.headed)
        print(f"ブラウザの版：{browser.version}", flush=True)
        for name in options.pages:
            for index, viewport in enumerate(options.widths):
                started = time.time()
                context = browser.new_context()   # 回・幅ごとに新しく（保存した入力・確認済を持ち越さない）
                result = check_one(context, base, name, viewport, index == 0, out_dir)
                context.close()
                results.append(result)
                marks = " ".join(f"{item}{result.mark(item)}" for item in Result.ITEMS)
                print(f"{name:>5} {viewport:>9}  {marks}  （{time.time() - started:.0f}秒）", flush=True)
        browser.close()
    if server:
        server.shutdown()

    write_report(results, options.browser, out_dir)
    return 0 if all(r.ok() for r in results) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")   # Windows の文字コードでも日本語を出せるように
    sys.exit(main())

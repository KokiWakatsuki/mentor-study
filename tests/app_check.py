"""
アプリ側の確認．第3回の手順を機械で再現する．

  1. ベリーウォッチを一時フォルダに clone し，docker compose up -d --build
  2. sensor.py を動かし，8棟分を1回送信したら止める
  3. /api/houses が8棟を返し，各棟の is_cold が「温度 < 8.0」と一致する
  4. app.py の COLD_LIMIT を 10.0 に書き換え → Reloading → 「温度 < 10.0」と一致する
  5. git checkout -- app.py（VS Code の「変更を破棄」と同じ）→ 8.0 に戻る
  6. 後片付け（compose down，一時フォルダの削除）

実行：python3 tests/app_check.py [--repo URL またはフォルダ]
結果は標準出力と tests/out/app_report.md に書く．1つでも × なら終了コード 1．
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request


# ============================================================
# 設定
# ============================================================

REPO_URL = "https://github.com/KokiWakatsuki/berry-watch.git"
BASE_URL = "http://localhost:8000"
PROJECT = "berrywatch-check"       # compose のプロジェクト名．ほかのコンテナと混ざらないように
HOUSE_COUNT = 8
START_TIMEOUT = 300                # 初回の build を含めた起動の待ち時間（秒）
RELOAD_TIMEOUT = 60                # 保存してから読み直すまでの待ち時間（秒）
SENSOR_TIMEOUT = 60                # sensor.py が8棟を送るまでの待ち時間（秒）
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


# ============================================================
# 小さな部品
# ============================================================

results = []   # （項目，○／×，中身）


def record(item, ok, detail=""):
    results.append((item, "○" if ok else "×", detail))
    print(f"[{'○' if ok else '×'}] {item}  {detail}", flush=True)
    return ok


def run(args, cwd=None, check=True, capture=False):
    print("$ " + " ".join(args), flush=True)
    return subprocess.run(args, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.STDOUT if capture else None)


def compose(workdir, *args, capture=False, check=True):
    return run(["docker", "compose", "-p", PROJECT, *args], cwd=workdir, capture=capture, check=check)


def get_json(path):
    with urllib.request.urlopen(BASE_URL + path, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_until(condition, timeout, interval=1.0):
    """condition() が真を返すまで待つ．例外は「まだ」とみなす．"""
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            value = condition()
            if value:
                return value
        except Exception as error:  # 起動途中は接続できないことがある
            last_error = str(error)
        time.sleep(interval)
    raise TimeoutError(last_error or "時間切れ")


def compose_logs(workdir):
    return compose(workdir, "logs", "--no-color", "app", capture=True, check=False).stdout


def set_cold_limit(workdir, old, new):
    path = os.path.join(workdir, "app.py")
    with open(path, encoding="utf-8") as file:
        text = file.read()
    before = f"COLD_LIMIT = {old}"
    if text.count(before) != 1:
        raise RuntimeError(f"app.py に「{before}」が1か所ではない")
    with open(path, "w", encoding="utf-8") as file:
        file.write(text.replace(before, f"COLD_LIMIT = {new}"))


# ============================================================
# 確認
# ============================================================

def check_cold(limit, label):
    """全棟の is_cold が「温度 < limit」と一致するかを調べる．"""
    houses = get_json("/api/houses")
    rows = []
    mismatch = []
    for house in houses:
        today = get_json(f"/api/houses/{house['id']}/today")
        if not today.get("has_data"):
            mismatch.append(f"{house['id']}号棟：記録なし")
            continue
        expected = today["temperature"] < limit
        rows.append(f"{house['id']}:{today['temperature']}{'低' if today['is_cold'] else ''}")
        if today["is_cold"] != expected:
            mismatch.append(f"{house['id']}号棟 {today['temperature']}℃ is_cold={today['is_cold']}")
    cold = sum(1 for row in rows if row.endswith("低"))
    detail = f"低温 {cold}/{len(rows)} 棟（{' '.join(rows)}）"
    if mismatch:
        detail += "　不一致：" + "，".join(mismatch)
    return record(f"{label}：is_cold が「温度 < {limit}」と一致", not mismatch and len(rows) == HOUSE_COUNT, detail)


def wait_reload(workdir, logs_before, limit):
    """ログに Reloading が増え，/api/settings が新しい基準を返すまで待つ．"""
    count_before = logs_before.count("Reloading")
    try:
        wait_until(lambda: compose_logs(workdir).count("Reloading") > count_before, RELOAD_TIMEOUT)
        record(f"COLD_LIMIT = {limit} の保存でログに Reloading", True)
    except TimeoutError:
        record(f"COLD_LIMIT = {limit} の保存でログに Reloading", False, f"{RELOAD_TIMEOUT}秒待っても出ない")
        return False
    try:
        wait_until(lambda: get_json("/api/settings")["cold_limit"] == limit, RELOAD_TIMEOUT)
        return record(f"/api/settings の cold_limit が {limit}", True)
    except TimeoutError as error:
        return record(f"/api/settings の cold_limit が {limit}", False, str(error))


def run_sensor_once(workdir):
    """sensor.py を動かし，8棟分の送信が終わったら止める（sensor.py は変えない）．"""
    process = subprocess.Popen([sys.executable, "-u", "sensor.py"], cwd=workdir, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = []
    deadline = time.time() + SENSOR_TIMEOUT
    try:
        while len(lines) < HOUSE_COUNT and time.time() < deadline:
            line = process.stdout.readline()
            if line == "":
                break
            print("  sensor> " + line.rstrip(), flush=True)
            lines.append(line)
    finally:
        process.terminate()
        process.wait(timeout=10)
    sent = sum(1 for line in lines if "を送信" in line)
    return record("sensor.py が8棟を送信", sent == HOUSE_COUNT, f"送信 {sent} 棟")


def check(options):
    temp_dir = tempfile.mkdtemp(prefix="berry-watch-check-")
    workdir = os.path.join(temp_dir, "berry-watch")
    started = False
    try:
        run(["git", "clone", "--depth", "1", options.repo, workdir])
        compose(workdir, "up", "-d", "--build")
        started = True

        # 起動を待つ
        try:
            wait_until(lambda: "Application startup complete" in compose_logs(workdir), START_TIMEOUT, 2)
            wait_until(lambda: get_json("/api/settings"), 30)
            record(":8000 が応答（Application startup complete）", True)
        except TimeoutError as error:
            record(":8000 が応答（Application startup complete）", False, str(error))
            print(compose_logs(workdir))
            return

        houses = get_json("/api/houses")
        record("/api/houses が8棟を返す", len(houses) == HOUSE_COUNT, f"{len(houses)} 棟")
        record("/api/settings の cold_limit が 8.0", get_json("/api/settings")["cold_limit"] == 8.0)

        if run_sensor_once(workdir):
            check_cold(8.0, "送信後")

        # COLD_LIMIT を 10.0 に変えて保存
        logs = compose_logs(workdir)
        set_cold_limit(workdir, "8.0", "10.0")
        if wait_reload(workdir, logs, 10.0):
            check_cold(10.0, "10.0 に変更後")

        # 変更を破棄（VS Code の ↶ と同じ結果）
        logs = compose_logs(workdir)
        run(["git", "checkout", "--", "app.py"], cwd=workdir)
        diff = run(["git", "status", "--porcelain", "app.py"], cwd=workdir, capture=True).stdout.strip()
        record("git checkout -- app.py で変更が消える", diff == "", diff)
        if wait_reload(workdir, logs, 8.0):
            check_cold(8.0, "変更を破棄後")
    except Exception as error:
        record("途中で止まった", False, f"{type(error).__name__}: {error}")
    finally:
        if started and not options.keep:
            # コンテナが root で作ったファイル（data/ など）は，コンテナの中で消す
            compose(workdir, "exec", "-T", "app", "rm", "-rf", "/app/data", "/app/__pycache__", check=False)
            compose(workdir, "down", "--rmi", "local", "--volumes", check=False)
        if options.keep:
            print(f"片付けずに残した：{workdir}")
        else:
            shutil.rmtree(temp_dir, ignore_errors=True)
            record("後片付け（compose down・一時フォルダの削除）",
                   not os.path.exists(temp_dir) and not port_in_use(8000))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=REPO_URL, help="clone する元（URL またはフォルダ）")
    parser.add_argument("--keep", action="store_true", help="終わっても片付けない（調べる用）")
    options = parser.parse_args()

    if port_in_use(8000):
        print("ポート 8000 が使用中．使っているものを止めてから実行してください", file=sys.stderr)
        return 2

    check(options)
    write_report()
    return 0 if all(mark == "○" for _, mark, _ in results) else 1


def write_report():
    lines = ["# アプリ側の確認", "", "| 項目 | 結果 | 中身 |", "|---|---|---|"]
    for item, mark, detail in results:
        lines.append(f"| {item} | {mark} | {detail.replace('|', '｜')} |")
    text = "\n".join(lines) + "\n"
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "app_report.md"), "w", encoding="utf-8") as file:
        file.write(text)
    print("\n" + text)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")   # Windows の文字コードでも日本語を出せるように
    sys.exit(main())

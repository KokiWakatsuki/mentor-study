# メンター勉強会

アプリの障害を解決し，再納品するまでを体験する勉強会の講義資料．
題材は架空のいちご農園の温度監視アプリ「ベリーウォッチ」．

- 公開ページ：https://kokiwakatsuki.github.io/mentor-study/
- 教材のアプリ：https://github.com/KokiWakatsuki/berry-watch

## ファイル構成

```
index.html        講義資料の一覧
02/〜11/          各回の資料（index.html）
style.css         スタイル
lesson.css        第4回以降の部品のスタイル（予想・コードを追う・練習問題など）
tip.js            用語の吹き出し
page.js           コピーボタン・確認済のチェック・進捗
lesson.js         第4回以降の部品の動き
judge-worker.js   練習問題の Python をブラウザ内で実行（Pyodide）
config.js         期ごとの設定（チームのリポジトリ名・公開する回）
gate.js           公開前の回を「準備中」にする（確認は URL に ?preview）
ubuntu/git-setup.sh  git の名前とメール，pull・エディタ・日本語のファイル名の設定
win/pc.txt        Windows の PC 確認スクリプト（PowerShell）
win/tools.txt     Windows の道具確認スクリプト（PowerShell）
win/wsl-check.txt Ubuntu が入らない（再起動をくり返す）原因の確認スクリプト
ubuntu/tools.sh   Ubuntu の道具確認スクリプト
```

## 動作確認

- `tests/app_check.py`：教材のアプリを起動し，第3回の手順（センサーの送信・`COLD_LIMIT` の変更と破棄）で低温の判定が正しく変わるかを確かめる
- `tests/pages_check.py`：全部の回を，よくある画面の幅（1280〜1920）で開き，エラー・読み込めないファイル・はみ出し・文字の重なり・部品の動き（練習問題の判定など）を確かめる．写真と結果は `tests/out/` に保存

push すると GitHub Actions で自動で動く（Ubuntu の Chromium と Windows の Edge）．手元で動かすとき：

```bash
python3 tests/app_check.py
pip install -r tests/requirements.txt && python3 -m playwright install chromium
python3 tests/pages_check.py
```

# 研究データ分析ツール

`analyze_study.py`は、管理画面から出力した参加者ログCSVを読み込み、4用語版のH1〜H4を参加者別・群別に記述集計します。Python標準ライブラリのみで動作します。

## CSVの配置

研究データは`data-analysys/csv-data/`へ手動で配置してください。推奨は全参加者を含む`overview.csv`です。Excel互換CSVの`overview_excel.csv`も読み込めます。全体ログがない場合は、参加者別の`*_logs.csv`を複数読み込めます。

全体ログと参加者別ログを同時に指定すると、二重計上防止のためエラーにします。`.xlsx`、DBテーブル単体のCSV、回答者の自由記述を分析対象にする機能には対応していません。入力CSV自体は変更しません。

## 実行

リポジトリ直下で実行します。入力ファイルを自動検出する場合:

```sh
python3 data-analysys/python-assets/analyze_study.py
```

CSVを明示する場合:

```sh
python3 data-analysys/python-assets/analyze_study.py \
  --input data-analysys/csv-data/overview.csv
```

参加者別CSVを使う場合:

```sh
python3 data-analysys/python-assets/analyze_study.py \
  --input data-analysys/csv-data/P001_logs.csv data-analysys/csv-data/P002_logs.csv
```

出力は`data-analysys/results/`に作成します。既存ファイルを誤って上書きしないよう、同名の出力があると停止します。上書きが必要なときだけ`--force`を指定してください。結果には参加者コードが含まれるため、Git管理・公開・共有先に注意してください。内部UUIDと自由記述は結果CSV・レポートへ出力しません。

## 指標と扱い

- **H1 正答率の伸び:** 事前→再テスト1、再テスト1→再テスト2の各隣接ペアで、両テスト完答者の正答率差を百分率ポイントで算出します。事前テスト満点者は除外し、未完答ペアは欠測として別に数えます。
- **H2 同じ誤答タイプの再選択:** 各隣接ペアで、前回M1/M3だった項目のうち同じタイプを再選択した参加者別割合を算出します。両テスト完答が必要です。前回にM1/M3がない場合は適用対象外です。参加者割合の平均・中央値を主な要約とし、項目を合算した率は参考値として併記します。
- **H3 再テスト満点到達:** 事前テスト完答者のうち事前満点者を除き、再テスト1または2で満点に到達した割合を算出します。再テスト未受験・未完答も未到達として分母に含めます。
- **H4 教材評価:** 教材閲覧者の6項目を個別集計します。数値回答の有効数・平均・中央値・分布を出し、「評価できない」、未回答、未閲覧を区別します。難易度・量は中央が望ましい尺度なので、数値要約だけで判断せず分布も確認してください。

集計は`experiment_spec_version`・`protocol_id`・群ごとに分け、異なる仕様・protocolを合算しません。実験群−統制群は記述的な差であり、有意差検定や仮説支持の判定はしません。4用語以外の問題モードは集計対象外です。

H1/H2のペア完答、H3の対象者、H4の閲覧・欠測の扱いは、`analysis_report.md`と`group_summaries.csv`の各件数列にも出します。集計結果は研究計画・倫理審査上の承認を意味しません。

## テスト

実データを使わず、合成レコードのテストを実行します:

```sh
python3 -m unittest discover -s data-analysys/python-assets -p 'test_*.py'
```

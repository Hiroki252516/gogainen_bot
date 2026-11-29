# 4用語版テスト問題モード

## 現行条件（仕様版68・2026-11-29）

新規参加者は仕様版68 / `experiment-plan-2026-11-29-four-topic-post-training-wording-v1`で登録する。参加者用コードは半角数字1〜64桁を検証し、Participant.participant_codeへ保存する。Participant.idは生成UUID、display_codeは生成`P###`とする。参加者用コードは研究ログ・CSV/XLSXと参加者別ファイル名に使い、AI入力・アプリログ・ブラウザー永続領域には含めない。仕様版64の既存コードID、仕様版65・66の記録は保持し、仕様版64と67は有効な既存Cookieからv4で再開できる。仕様版65以下と仕様版66の旧protocolは読み取り専用。参加者APIは署名付きHttpOnly session cookieで認証する。4用語・4問・各10択、問題バンクv5、3択またはJ単独の採点、保存snapshotを使う確認問題、満点後早期終了を維持する。事前アンケートは`presurvey-four-topic-baseline-v12`で週あたりAI利用日数0〜7と理解度目安1・2・4・5を取得し、事後アンケートは`posttest-5point-v5`。

### 仕様版68の問題バンク改訂

[4用語版v5](../backend/app/seed/content/standard/four_topic_fundamentals_v5.yml)では「LLMの学習段階」の選択肢C・F・IとF・Iの訂正情報を改訂する。Cは追加訓練の目的、Fは事前学習の重みを引き継ぐ仕組み、Iは性能評価と訓練の区別を扱う。仕様版64と67は有効Cookieで[4用語版v4](../backend/app/seed/content/standard/four_topic_fundamentals_v4.yml)を利用できる。問題の保存キーと教材生成に渡す訂正情報をバンク版で分け、仮説集計は仕様版・protocol別とする。

### 仕様版63の履歴条件（参加者コード導入・週次アンケート統合前）

#### 仕様版63の履歴: 参加者コード主識別子

新規参加者は仕様版63 / `experiment-plan-2026-11-23-participant-code-primary-identifier-v1`で登録する。4用語・4問・各10択、進行、結果表示、採点、回答後確認、確認問題への保存snapshot再利用を維持し、LLMの学習段階の用語を「インストラクションチューニング」とする。当時の問題バンクは`split-actions-four-topic-v4`（[YAML](../backend/app/seed/content/standard/four_topic_fundamentals_v4.yml)）。v3は仕様版55・56、v4は仕様版57〜63の参加者向けに保持する。指示と対応する回答例で訓練し、指示に沿う応答を調整する内容へ設問・選択肢・提案群の教授対象をそろえた。選択肢役割と正解3択またはJ単独の採点、RAG検索節は変わらない。必要な全設問が採点済みで全問正解した事前・再テスト1/2・内部`final_test`の後は、結果表示snapshotに応じて確認後または直接surveyへ進み、学習・後続テストを省略する。当時の事後アンケートは`posttest-5point-v5`。

事前アンケートは`presurvey-four-topic-baseline-v11`を使用し、下位用語の表示名を「インストラクションチューニング」、`human_feedback_post_training`を「事後学習」とする。理解度質問は「{用語}の基本的な仕組みを、どの程度理解していますか。」、経験質問は「実験を始める前に、{用語}という用語を見たり聞いたりしたことがありますか。」とする。経験の第三選択肢は「判断できない」で、保存値`cannot_recall`を維持する。理解度は「ある」と回答した場合に5段階で尋ね、回答目安は「知らない」=1、「一部知っている」=2、「知っている」=4、「説明できる」=5とする。中央は`neither`として保存する。AI利用日数の質問文とAI利用自己評価3項目の聞き方を維持し、具体例は3項目すべてに表示する。事前AI自己評価3項目と事後評価7項目は整数1〜5のみで、「評価できない」は設けない。数値尺度は数字を上、文言を下に表示する。仕様版62以下の回答・評価不能値は変換しない。通常版・基礎理解版の事前アンケートは従来の`fine_tuning`項目を維持する。

仕様版51には独立した二つのprotocolがあり、issue-336では`split-actions-four-topic-v3`・`presurvey-four-topic-baseline-v4`（`instruction_tuning`）、issue-338では`split-actions-four-topic-v2`・`presurvey-four-topic-baseline-v3`を使用した。仕様版52にも、前者の問題・事前アンケートを引き継ぐprotocolと、後者の問題・事前アンケート・事後アンケートを引き継ぐprotocolがあった。仕様版53にも二つのprotocolがあり、`experiment-plan-2026-11-12-four-topic-instruction-tuning-perfect-test-early-exit-posttest-material-amount-v1`は事後v3と早期終了、`experiment-plan-2026-11-12-four-topic-instruction-tuning-posttest-material-amount-clarity-removal-v1`は事後v4の`system_clarity`削除を含む。仕様版54はこの二条件を統合する。仕様版50ではprotocolに応じて問題バンクv2またはv1と対応する事前アンケート版を復元し、仕様版49以下では`split-actions-four-topic-v1`を復元する。仕様版62以下の記録は保存時の内容として保持し、回答、表示順、snapshot、アンケート値を書き換えない。これらの旧仕様は閲覧専用。尺度・問題の難易度や教育効果は未検証であり、この実装変更は研究上の承認を意味しない。
#### 仕様版63の履歴: 週次AI利用頻度・理解度目安

仕様版63 / `experiment-plan-2026-11-23-presurvey-weekly-frequency-understanding-anchor-v1`では、事前アンケートv12（`presurvey-four-topic-baseline-v12`）を使う。AI利用日数は週0〜7日の8択を`general_ratings.ai_usage_days_per_week`へ整数で保存する。経験「ある」の用語に表示する理解度の回答目安は1・2・4・5（「知らない」「一部知っている」「知っている」「説明できる」）で、3は中間選択肢とする。仕様版62では同じv11名で異なるpayloadを使った2 protocolがあったため、旧回答はprotocolと保存値に従って保持し、変換しない。4用語、問題バンク、学習・テスト進行、事後アンケートは仕様版61から変更しない。仕様版63以下の参加者記録は読み取り専用で保全する。

## 仕様版61の採用時条件（履歴・2026-11-19）

新規参加者は仕様版61 / `experiment-plan-2026-11-19-presurvey-guidance-example-v1`で登録する。4用語・4問・各10択、進行、結果表示、採点、回答後確認、確認問題への保存snapshot再利用を維持し、LLMの学習段階の用語を「インストラクションチューニング」とする。当時の問題バンクは`split-actions-four-topic-v4`（[YAML](../backend/app/seed/content/standard/four_topic_fundamentals_v4.yml)）。v3は仕様版55・56、v4は仕様版57〜60を含む過去の参加者向けに保持する。指示と対応する回答例で訓練し、指示に沿う応答を調整する内容へ設問・選択肢・提案群の教授対象をそろえた。選択肢役割と正解3択またはJ単独の採点、RAG検索節は変わらない。必要な全設問が採点済みで全問正解した事前・再テスト1/2・内部`final_test`の後は、結果表示snapshotに応じて確認後または直接surveyへ進み、学習・後続テストを省略する。現行事後アンケートは`posttest-5point-v5`。

事前アンケートは`presurvey-four-topic-baseline-v10`を使用し、下位用語の表示名を「インストラクションチューニング」、`human_feedback_post_training`を「事後学習」とする。理解度質問は「{用語}の基本的な仕組みを、どの程度理解していますか。」、経験質問は「実験を始める前に、{用語}という用語を見たり聞いたりしたことがありますか。」とする。経験の第三選択肢は「判断できない」で、保存値`cannot_recall`を維持する。AI利用日数の質問文とAI利用自己評価3項目の聞き方を維持し、具体例は3項目すべてに表示し、3項目目は「AIが答えた営業時間を、お店の公式サイトで確認する。」とする。理解度は「ある」と回答した場合に5段階（全く理解していない／あまり理解していない／どちらとも言えない／ある程度理解している／よく理解している）で尋ね、中央を`neither`として保存する。事前AI自己評価3項目と事後評価7項目は整数1〜5のみで、「評価できない」は設けない。数値尺度は数字を上、文言を下に表示する。仕様版60以下の回答・評価不能値は変換しない。通常版・基礎理解版の事前アンケートは従来の`fine_tuning`項目を維持する。

仕様版51には独立した二つのprotocolがあり、issue-336では`split-actions-four-topic-v3`・`presurvey-four-topic-baseline-v4`（`instruction_tuning`）、issue-338では`split-actions-four-topic-v2`・`presurvey-four-topic-baseline-v3`を使用した。仕様版52にも、前者の問題・事前アンケートを引き継ぐprotocolと、後者の問題・事前アンケート・事後アンケートを引き継ぐprotocolがあった。仕様版53にも二つのprotocolがあり、`experiment-plan-2026-11-12-four-topic-instruction-tuning-perfect-test-early-exit-posttest-material-amount-v1`は事後v3と早期終了、`experiment-plan-2026-11-12-four-topic-instruction-tuning-posttest-material-amount-clarity-removal-v1`は事後v4の`system_clarity`削除を含む。仕様版54はこの二条件を統合する。仕様版50ではprotocolに応じて問題バンクv2またはv1と対応する事前アンケート版を復元し、仕様版49以下では`split-actions-four-topic-v1`を復元する。仕様版60以下の記録は保存時の内容として保持し、回答、表示順、snapshot、アンケート値を書き換えない。これらの旧仕様は閲覧専用。尺度・問題の難易度や教育効果は未検証であり、この実装変更は研究上の承認を意味しない。

## 仕様版48の履歴条件

以下は仕様版48当時の旧6仮説と集計条件の記録であり、現行の`four-hypotheses-v1`ではない。現行指標は[評価指標](12_evaluation_metrics.md)を参照。

仕様版48 / `experiment-plan-2026-11-10-presurvey-exposure-understanding-split-v1`では、問題モード・結果表示・テスト進行など仕様版47の条件を維持し、事前アンケートだけを版付きで更新する。RuntimeSettingの保存済みモードを維持し、未設定時に4用語版を既定とする。全問題モードで事前テストを全問正解した参加者は「事前テスト → （結果表示ONなら結果確認） → 事後アンケート」と進み、学習、内部`final_test`、再テストは行わない。結果表示OFFの場合は、結果画面を挟まずsurveyへ進む。事前未達者は従来どおり誤答用語だけを学習対象とする。4用語版の事前未達経路は「事前テスト → 学習 → 再テスト1 → 学習 → 再テスト2 → アンケート」のまま。再テスト1満点後も全4用語を学習し、再テスト2は満点・未達を問わずsurveyへ進む。4用語版では内部`final_test`を使わない。他の問題・採点・学習確認・テスト回数上限は変更しない。

事前満点者は`pretest_perfect_early_exit`として別経路に記録する。当時の旧6仮説ではH1・H2・H6を対象外として値を補完せず、登録者総数・満点者数とは別に適用分母と対象外数を示した。旧H3〜H5の対象外規則も維持した。仕様版47以下は閲覧専用とし、保存済みの参加者・問題・回答・教材・snapshot・旧アンケート回答は変更しない。早期終了経路による測定特性や研究上の承認は未確認である。

## 事前アンケート（仕様版48の履歴）

4用語版の事前アンケートは`presurvey-four-topic-baseline-v2`を使う。用語経験はTransformer、事前学習、指示チューニング、人の評価・好みを用いる事後学習、マルチエージェント、記憶プロセスの6項目を個別に取得する。「ある／ない／覚えていない」で経験を尋ね、「ある」の場合だけ4段階理解度を表示する。「ない」「覚えていない」の理解度は未提示としてnull保存する。直近30日のAI利用日数と、AI利用の3行動についての5段階自己評価も取得する。定義は提示しない。API・項目の詳細は[事前アンケート](49_presurvey_baseline.md)。

## 仕様版46の履歴条件

仕様版46 / `experiment-plan-2026-11-09-four-topic-default-two-retests-v1`では4用語版の事前満点後も全用語を学習し、再テスト1・2へ進んだ。仕様版47でこの経路を変更した。仕様版46以下の記録は当時の内容で保持する。

仕様版46以下は閲覧専用とし、保存済み問題・回答・教材・snapshotを変更しない。仕様版45には二つのprotocolがあり、`experiment-plan-2026-11-09-four-topic-two-retest-rounds-v1`は未設定時の既定を現行版、`experiment-plan-2026-11-09-four-topic-foundation-default-v1`は未設定時の既定を4用語版とした。protocol IDおよび保存済み`test_content_mode`に基づいて当時の問題バンクを復元する。仕様版44の記録も当時の`test_content_mode`から復元する。

## 導入時条件（仕様版44・履歴）

仕様版44 / `experiment-plan-2026-11-09-four-topic-foundation-v1`で追加した新規参加者向けの第3モードである。仕様版44では管理画面の「テスト問題モード」で従来の「現行版（場面応用）」「基礎理解版」を維持し、「4用語版」を選べた。仕様版45では固定2回フローprotocolと既定値変更protocolが別々に存在した。前者では現行版を既定とし、後者ではRuntimeSetting保存値を維持したまま未設定時の既定値を`four_topic_fundamentals`へ変更した。どちらも3モード切替を維持し、選択値を登録時に`Participant.test_content_mode`へsnapshotした。仕様版45以下の参加者は既存方針に従い閲覧専用となる。

対象用語と順序は`Transformer` (`transformer`)、`LLMの学習段階` (`llm_training_stages`)、`マルチエージェント` (`multi_agent_four_topic`)、`記憶プロセス` (`memory_process_four_topic`)である。従来2モードの3用語セットや保存済みParticipantの対象用語・回答は変更しない。

## 問題・確認問題

問題の正本は`backend/app/seed/content/standard/four_topic_fundamentals_v1.yml`。添付された第1〜4問の参加者向け設問文・選択肢本文を使用し、各問10択とする。内部役割はA〜Cが正解、D〜FがM1、G〜IがM3、Jがunknown。参加者には役割・分類理由・訂正対象を送らない。

仕様版44では事前テスト、再テスト1・2、内部`final_test`で各用語の同一問題・選択肢を使用し、`final_test`は再テスト1相当だった。各問は正解A〜Cの3つを選択するか、J「わからない」のみを選ぶ。Jと他選択肢の併用、3つ未満・超過、未回答は受け付けない。ランダム配置ではJを最後に固定し、他の9択を決定的に再配置する。表示順は問題snapshotに保存する。仕様版45・46でも問題内容・配置・採点は変更しないが、4用語版では内部`final_test`を実行しない。

学習確認は直前テストで不正解だった問題がある場合、その保存済み本文・選択肢snapshotを再利用する。問題と選択肢は再テストと共通だが、学習確認の回答はテスト回答とは別に保存・採点する。再テスト1が未達の場合は不正解用語を学習し、確認問題でも3つ選択またはJ単独の複数選択UIを使う。満点時にはこの学習確認を開始しない。既存2モードの単一選択・グループ確認動作は変えない。

テスト回答後の同一画面確認では、選択した選択肢ごとの正誤を色とラベルで示し、設問全体の正誤も別に表示する。未選択肢の正誤は表示しない。回答前の出題データには個別正誤を含めない。この表示は保存済み回答を持つ進行中の参加者にも適用する。

## 学習・教材

学習対象と進行順は登録時の4用語カタログに従う。満点でないテスト回では、誤答問題に対応する用語だけを診断・学習対象にする。必要な全設問が採点済みで満点の場合は学習対象を設定せず、結果表示snapshotに応じて確認後または直接surveyへ進む。問題内のM1/M3/unknownの固定分類と既存の両群教授方針を使い、採点・診断を生成AIへ委ねない。

Transformerの教材検索は`rag_ready_教材`の節`1.1.2.4`を、LLMの学習段階は同資料の節`1.1.3.2`を検索対象に指定する。残り2用語の検索条件は各用語の設定に従う。既存3用語モードのRAG検索先、教材生成prompt、教授契約は変更しない。検索indexが利用できない場合も新モード用の対象節を監査情報に保持し、別資料へ黙って切り替えない。

## 事前アンケート・集計

仕様版44〜47の4用語版参加者は`presurvey-four-topic-baseline-v1`を使い、4用語知識項目の回答を保存した。保存済み回答は仕様版48の6用語・経験別形式へ変換しない。現行の事後アンケートはシステム評価・教材評価・任意自由記述を使い、教材評価の仮説指標は事後phaseだけを参照する。

仕様版44〜48当時の旧6仮説、参加者ログ、CSV/XLSXは`test_content_mode`を識別し、4用語版を対象4問・4用語で独立集計した。これは現行の指標構成ではない。現行の4仮説評価とモード別の集計条件は[評価指標](12_evaluation_metrics.md)を参照。

## 互換性・研究上の注意

問題ID・construct key・問題バンク`split-actions-four-topic-v1`は既存モードと独立している。旧回答は保存時の問題・選択肢snapshotを優先する。起動時seed補修は現行仕様版とprotocolに限定し、仕様44以下の既存記録・問題・回答・教材・snapshot・評価は変更しない。仕様44以下と旧protocolは閲覧専用である。

同じ問題を事前・再テスト・確認で繰り返すため、練習効果が生じる可能性がある。現行版・基礎理解版との難易度や測定特性、回次間の同等性は実証済みではない。この実装・受入試験は研究上の承認を意味しない。収集開始前に研究者が問題内容・事前アンケート・運用条件を確認する。

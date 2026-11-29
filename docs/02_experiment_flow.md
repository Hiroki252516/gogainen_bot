# 実験フロー

## 仕様版67の現行フロー（2026-11-29）

新規参加者は仕様版67 / `experiment-plan-2026-11-29-participant-code-research-data-two-attempt-material-fallback-v1`を使い、`four_topic_fundamentals`に固定する。参加者用コード（半角数字1〜64桁）は検証後、Participant.idとは別の一意な`Participant.participant_code`に保存する。参加者APIは24時間有効な署名付きHttpOnly Cookieを要求する。仕様版64の既存参加者はコードID・DB記録・既存Cookieを維持し、有効ブラウザーセッションから再開できる。仕様版65以下と仕様版66の別protocolは読み取り専用。問題バンクは`split-actions-four-topic-v4`、事前アンケートは`presurvey-four-topic-baseline-v12`、事後アンケートは`posttest-5point-v5`。事前では週あたりAI利用日数を0〜7の整数で保存し、理解度の回答目安に1・2・4・5を示す。必要な全設問が採点済みで全問正解した事前・再テスト1/2後は、結果表示snapshotに従って確認後または直接事後アンケートへ進み、学習・後続テストを省略する。未達時は従来経路を維持し、内部`final_test`は履歴復元用に残す。教材生成検証は最大2候補で、2候補とも不合格なら最初の表示可能候補を返す。安全性不合格も例外にせず、正答漏えいの可能性を監査記録と教材確認で扱う。候補がない場合のみ503とする。仮説集計は仕様版・protocol別に行い、現行評価`four-hypotheses-v1`のH1〜H4で旧仕様版を混合しない。仕様版52の対応2 protocolに限り評価サマリーを追加できる。[統合仕様版67](67_participant_code_and_material_fallback.md)、[参加者コードの仕様版66](66_participant_code_research_data.md)、[fallbackの仕様版66](66_two_attempt_material_fallback.md)、[API](08_backend_api_spec.md)、[データモデル](07_data_model.md)、[セキュリティ](15_security_privacy.md)、[事前アンケート](49_presurvey_baseline.md)、[4用語版](51_four_topic_foundation_mode.md)、[評価指標](12_evaluation_metrics.md)。

## 仕様版65の履歴フロー（2026-11-27）

仕様版65 / `experiment-plan-2026-11-27-generated-participant-id-v1`では、登録コードを検証後に破棄し、Participant.idをUUID、display_codeを`P###`とした。仕様版66には、コードを研究データへ保存するprotocolと教材生成fallbackを更新するprotocolの2つが存在した。仕様版67で両条件を統合し、仕様版65・66の既存記録は当時のprotocolのまま読み取り専用で保持する。

## 仕様版63の履歴フロー（2026-11-23）

仕様版64 / `experiment-plan-2026-11-23-participant-code-primary-identifier-presurvey-weekly-frequency-understanding-anchor-v1`では参加者コードを新規Participant.idとして保存した。仕様版65ではこの登録方法を廃止し、新規コードを検証後に破棄する。v64の既存ID・回答は変更しないが、有効な既存Cookieがある参加者は進行を再開できる。

## 仕様版62の履歴フロー（2026-11-22）

仕様版62には理解度回答目安更新と週単位AI利用日数への変更が別protocolとして存在した。どちらもv11を使っていたため、仕様版64ではv12を使用する。仕様版62以下の回答・snapshotは変換しない。

## 仕様版61の採用時フロー（履歴・2026-11-19）

仕様版61は`experiment-plan-2026-11-19-presurvey-guidance-example-v1`、問題バンクv4、事前アンケートv10、事後アンケートv5を使った。経験質問の第三選択肢は「判断できない」、理解度は「基本的な仕組み」、理解度中央は`neither`。AI利用日数は30日区分で、AI自己評価3項目には具体例を表示した。4用語版の用語表示は「インストラクションチューニング」「事後学習」。当時は参加者用コードを検証後破棄していた。仕様版64では参加者コードを主キーとして保存する。

## 仕様版48のフロー（履歴）

仕様版48当時は、同意後にモード別事前アンケート、事前テストへ進んだ。事前アンケートでは6用語の見聞き経験を必須取得し、「ある」の場合だけ理解度を必須表示した。AI利用頻度は直近30日の日数、使いこなしは3行動について取得し、回答保存後に事前テストへ進んだ。事前テスト未達なら誤答用語だけを学習し、事前テスト満点なら学習・内部`final_test`・再テストを行わず事後アンケートへ進んだ。結果表示ONでは結果確認後に、OFFでは結果確認を省いて直接surveyへ遷移した。仕様版48では4用語版の事前未達者は再テスト1後も学習し、再テスト2まで進んだ。旧指標の対象外規則を含む当時の条件は履歴であり、現行フロー・指標とは区別する。仕様版49以下は当時の記録を保全する。[事前アンケート](49_presurvey_baseline.md)、[4用語版](51_four_topic_foundation_mode.md)、[評価指標](12_evaluation_metrics.md)。

仕様版46では既定値を4用語版に統一し、事前満点でも学習する固定2回フローを適用した。仕様版47で事前満点時のみ早期終了へ変更した。

## 仕様版43当時のフロー（履歴）

仕様版43 / `experiment-plan-2026-11-08-basic-understanding-question-mode-v1`では、同意・事前アンケート後に、登録時固定のテスト問題モードで事前テストへ進む。新規参加者の管理設定は`application`（既定・場面応用）または`basic_understanding`。テストは各用語の設問1のみ計3問で、従来の設問ごとの答え合わせ・結果非表示条件を維持する。採点・確認問題は同じモードの問題と保存snapshotを使う。集計はモード別に分離する。難易度低下・モード間同等性・研究上の承認は確認済みではない。[問題モード](50_basic_understanding_question_mode.md)。

## 目標と現行経路

計画書の手順は、事前テスト、必要な用語の学習、再テスト、未達用語の再学習、満点または中断後のアンケートという流れ。現行4仮説の測定上の回数・対象経路は[01](01_research_requirements.md)と[12](12_evaluation_metrics.md)に定める。評価指標版変更は画面遷移・回答・進行条件を変えない。

仕様版48で導入した事前アンケートと4用語版の条件は、それぞれ[事前アンケート](49_presurvey_baseline.md)と[4用語版フロー](51_four_topic_foundation_mode.md)を参照する。仕様版50で理解度質問・4用語版表記・教材量設問文を更新し、仕様版51で4用語版の問題とアンケートをインストラクションチューニング表記へ戻した。仕様版52で教材量設問文を再度簡潔化し、仕様版53で4用語版v3と全テスト満点後の早期終了を統合した。旧仕様版の記録と現行フローを区別する。

仕様版42では新規登録・出題・学習・集計は通常版だけを扱い、問題バンクの切替経路はなかった。旧条件の保存データ削除は通常の起動・seedから分離し、[専用削除手順](../backend/scripts/purge_easy_mode_data.py)で明示実行する。

## 仕様版42の履歴フロー

1. start → consentで参加コードA/Bを受け取り、新しい参加者を作成する。
2. presurveyで用語事前知識6項目と普段のAI利用2項目へ回答し、必須8項目を保存してからpretestへ進む。未回答のまま事前テストは開始できない。
3. pretestで各用語の設問1だけ（計3問）へ回答する。各回答後に本人の選択と正誤を確認し、3問完了後に固定採点する。テスト全体の結果画面は表示しない。
4. 学習対象があればlearning_targetsから用語順に学習する。学習対象がなければ内部final_testへ進む。
5. 学習はAI教材＋固定確認問題。1用語・1セッションあたりの回答上限は既存仕様に従う。正解または上限到達後に次の対象へ進み、不正解の用語は未達のまま残る。
6. 全対象の学習後、retestで各用語の設問1だけ（計3問）へ回答し、各回答後に本人の選択と正誤を確認する。採点済みバッチは未回答を含めて1回とし、全問未回答は採点しない。初回未達は既存の再学習経路へ進み、最終回未達は未達のままsurveyへ進む。満点ならsurveyへ進む。
7. 事前テストで満点だった参加者は内部final_testへ進み、各用語の設問1だけ（計3問）へ回答後に本人の選択と正誤を確認する。採点結果に応じ、満点ならsurvey、不正解・未回答があれば既存の学習後retest_v2へ進む。
8. survey（事後アンケート）保存後にfinish。

事前アンケートはphase=presurvey、事後アンケートはphase=posttestで別々に記録する。事前はモード別の版付きで経験・条件付き理解度・AI利用回答を保存する。現行事後v4はシステム評価1項目・教材評価6項目（閲覧者のみ必須）・任意自由記述とし、H4は教材評価6項目を個別に参照する。仕様版52のv3/v4回答は各protocol当時の内容で保全する。[画面仕様](09_frontend_ux_flow.md)、[評価定義](12_evaluation_metrics.md)、[保存契約](49_presurvey_baseline.md)を参照する。

事前後の問題variantは採点回次に対応して全用語共通に選ぶ。用語別の回答件数から回次を推測しない。学習後回数retest_cycles_completedはfinal_testを含めず、上限用のpost_pretest_tests_completedには採点済みfinal_testを加える。テスト回答中はチャット・ヒント・即時正解を表示しない。既存結果画面では従来どおり正誤を表示する。

学習ギブアップはretestへ進む。retest/final_testの実験ギブアップはsurveyへ進む。採点・ギブアップ・再送・先行生成は仕様版の確認後に実行する。学習確認の出題規則は両群共通で、unknownはenrichment、M1/M3はconceptual_change。同じ状態・回答・ターンなら同じ問題とvariantを使う。

仕様版42採用時には、仕様版41以下、旧protocol_id、NULL・未対応版の記録を閲覧専用で保全していた。新規開始は同意を取り直して新しいIDを作成した。当時の参加者には仕様版42を保存し、教材内解説では辞書v4を意味参照として生成入力に含め、本文では逐語転載せず文脈に合わせて言い換えた。本文は800文字程度を目安にし、文字数の上下限による合否判定や長さだけを理由にした再生成を行わなかった。教材の右側注釈欄は表示せず、統制群には群別の自然言語方略指示を送らず、提案群だけに診断・教授指示を追加した。旧版の保存済み教材・注釈snapshot・監査記録は変更しない。[事前アンケート](49_presurvey_baseline.md)、[教材モード](41_learning_glossary_material_mode.md)、[文字数目標](42_learning_glossary_material_length.md)、[辞書と言い換え](43_glossary_definition_paraphrase.md)、[PRETEST履歴](44_pretest_content_revision.md)、[RAG注釈](49_rag_glossary.md)。通常版ペア確認の契約は[40](40_question_pair_answer_review.md)に記録する。

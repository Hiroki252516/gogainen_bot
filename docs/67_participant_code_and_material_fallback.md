# 仕様版67：参加者用コード保存と教材生成フォールバックの統合

## 仕様版67のprotocol

仕様版67 / `experiment-plan-2026-11-29-participant-code-research-data-two-attempt-material-fallback-v1`を新規参加者へ適用していた。仕様版68への切替後も、有効なCookieがあれば既存の参加者はv4で再開できる。仕様版66で別々に記録された「参加者用コードを研究データへ保存」と「教材生成を最大2回検証して初回候補へfallback」の両方を統合する。問題バンク、採点、学習進行、事前・事後アンケート、評価指標、教材prompt・Schemaは変更しない。

## 参加者用コード

- 同意画面では「参加者用コードを入力してください（必須）」と表示し、形式確認後に破棄する説明文は表示しない。
- `participant_code`を半角数字1〜64桁として検証し、UUIDのParticipant.idとは別の一意な`Participant.participant_code`へ文字列で保存する。先頭の0を保持し、重複コードは登録を拒否する。旧クライアント用の`research_code`入力名も受け付ける。
- Participant.idは生成UUID、display_codeは生成`P###`。新しい列は既存参加者にNULLで追加し、旧行を補完・変更しない。同意文書版は`consent-2026-11-29-participant-code-research-data-v1`。
- 参加者ログ、仮説指標、参加者関連CSV/XLSXと参加者別ファイル名には参加者用コードを出力する。氏名との対応表は研究者がアプリ外で管理する。
- AI入力、アプリ運用ログ、ブラウザーのlocalStorage/sessionStorageには参加者用コードを含めない。登録フォームは成功後に入力値を消去し、登録応答にはParticipant.idとdisplay_codeだけを返す。冪等性記録にはコードを含む要求のSHA-256 fingerprintだけを保持し、生の要求と応答JSONにはコードを保存しない。

## 教材生成の検証とfallback

- 構造、教授契約、本文証拠、指定方略、安全性の既存検査を初回生成と再生成の最大2候補へ適用する。
- 1候補目が表示可能なら、2候補目が検証不合格または生成失敗でも1候補目を返す。1候補目が表示可能でなく2候補目が表示可能なら2候補目を返す。表示可能な候補がない場合は503とする。
- 両候補が検証不合格でも、1候補目が表示可能なら不合格のまま返す。安全性検査の不合格もfallback対象となるため、固定テスト問題や正答が漏れる可能性がある。教材本文は研究者が目視確認する。
- 検証候補数、生成呼び出し数、検証結果、fallback理由、返却候補番号をAICallLogとTutorTurnの既存JSON監査情報へ保存する。DB列・公開API形状・prompt・Schemaは追加しない。

## 既存protocolの保全

仕様版66には、`experiment-plan-2026-11-29-participant-code-research-data-v1`と`experiment-plan-2026-11-29-two-attempt-material-fallback-v1`の2 protocolがある。両protocolの保存済みデータは当時のまま保持し、現行の仕様版67へ遡及変更しない。仕様版64は既存のParticipant.idと記録を保ち、有効な既存Cookieがある場合に限り再開できる。仕様版65以下（仕様64の例外を除く）および仕様版66の参加者操作は読み取り専用とする。仕様版・protocol別の集計を維持する。

## 研究上の承認

文書・実装・受入更新は、研究計画・同意文書の研究倫理上の承認を意味しない。参加者用コードの保存・出力と、安全性不合格候補を返し得るfallbackの運用について、実験開始前に研究者が承認状況を確認する。

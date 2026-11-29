# 仕様版66：参加者用コードを研究データへ保存

## 現行protocol

仕様版66 / `experiment-plan-2026-11-29-participant-code-research-data-v1`を新規参加者へ適用する。変更対象は参加者用コードの保存と研究用出力であり、4用語版、問題、採点、学習内容、アンケート、進行条件、評価指標は仕様版65から変更しない。

## 登録画面と保存

- 同意画面の入力ラベルは「参加者用コードを入力してください（必須）」とする。入力後に値を破棄する説明文は表示しない。
- `participant_code`を半角数字1〜64桁として検証し、Participant.participant_codeへ保存する。旧クライアントの`research_code`入力名も互換受付する。
- 先頭の0を含め入力値を文字列として保持し、Participant.participant_codeには一意制約を設ける。重複コードは登録を拒否する。
- Participant.idはシステム生成UUID、display_codeはシステム生成`P###`を維持する。Participant.participant_codeをDB起動時に追加し、既存参加者行はNULLのまま保つ。仕様64/65の既存ID、コード、snapshot、回答を移行・補完・変更しない。
- 同意文書版は`consent-2026-11-29-participant-code-research-data-v1`。

## 研究データとコードの取扱い

- Participant.participant_codeをparticipant logs、管理画面の参加者ログ、仮説指標、参加者別CSV/XLSX、および参加者関連テーブルのCSVへ出力する。参加者別ログのファイル名は参加者用コードを使う。
- 参加者用コードと氏名の対応表は研究者がアプリ外で管理する。アプリは氏名・学籍番号を取得せず、対応表を管理するAPI/UIを設けない。
- 参加者用コードをAI入力、アプリの運用ログ、localStorage/sessionStorageへ保存しない。登録フォームは成功時に入力欄を消去する。登録応答は内部Participant.idとdisplay_codeを返す。
- IdempotencyRecord.request_hashは`participant_code`を含む要求のSHA-256 fingerprintを保持する。生の登録要求は保存せず、response_jsonにも参加者用コードは含めない。同じキーでコードの異なる要求が来た場合は冪等性競合として拒否する。
- 参加者APIは従来どおり24時間有効な署名付きHttpOnly Cookieを要求する。`PARTICIPANT_SESSION_SECRET`は32文字以上の安定した値を使用する。

## 既存protocolと集計

仕様版64の既存Participant.idは参加者コードのまま保持し、有効な既存Cookieから再開できる。仕様版65の既存UUID、表示コード、記録、Cookieも保持して再開可能とする。仕様版63以下・NULL・未対応protocolは参加者操作に対して読み取り専用とする。

仕様版64・65・66のログと集計はprotocol・仕様版を区別し、参加者コードの列を追加しても既存の値や保存済みサマリーを上書きしない。

## 研究上の承認

仕様・同意文書・実装の変更は、指導教員または研究倫理審査の承認を意味しない。研究開始前に、研究計画書・同意文書・参加者への説明・対応表の管理方法を研究者が確認する。

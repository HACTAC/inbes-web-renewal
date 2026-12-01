# INBES Web Renewal Project Rules

## Project Context

- Project name: INBES Webサイトリニューアル
- Repository owner: HACTAC
- Technology and runtime: Astro、Tailwind CSS、静的出力、Node.jsは開発・ビルド時のみ
- Environments: local development、GitHub Pages review、Cloudflare Pages staging（導入予定）、mixhost production
- Human approval owner: TAKIWAKI Daisuke

## Agent workflow

- 採用版の共通標準に従い、変更の影響に応じてモデル、分担、独立レビュー、検証を選ぶ。依頼範囲と案件固有の明示的な制限を守る。
- サブエージェントの命名には短い水生生物名を使う。画面表示名を読み戻せない場合も、必要なレビューは依頼し、担当の識別子と結果を記録して作業を進める。

## Non-Negotiable Safety Rules

- Authentication and authorization: 本番の静的サイトには認証機能を持たせない。ステージングの閲覧制限はサイト内へ実装せず、Cloudflare Accessで管理する。Accessの新設・変更は別途設計し、実行直前に承認を得る。
- Data isolation and privacy: 顧客情報、フォーム内容、実績掲載可否、メールアドレスをリポジトリへ記録しない。公開許可のないクライアント情報を推測して掲載しない。
- Secret handling: APIキー、SMTP認証情報、FTP認証情報、個人情報、実運用の送信先をソースコード・Knowledge・標準ファイルへ保存しない。
- Destructive operation limits: 既存変更、未追跡ファイル、公開データを承認なく削除・復元・上書きしない。

## Approval-Gated Operations

- Production deployment: mixhostへの本番反映はTAKIWAKI Daisukeの明示承認を得る。確定した公開範囲の承認がすでにある場合は再取得しない。
- Database migration or destructive data operation: 現在はDB・migrationを使用しない。将来導入時は別途承認する。
- Real email or notification: 実メール送信、フォームの本番送信先接続、自動返信の有効化は実行直前に承認を得る。
- Real payment or billing: 対象外。
- External service configuration: DNS、メール、解析、CMS、ホスティング設定の変更は実行直前に承認を得る。

## Infisical Project Read Authority

- 2026-10-08の本人明示指示により、専用macOS Identityによる既存`inbes.jp` Project全体の読取りを許可する。dev/staging/prod、全path・key、現在/将来の項目が対象。環境・path・keyごとの追加承認を要求しない。
- Project境界を維持し、他Projectへのmembership、書込み、権限管理は許可しない。NASのIdentity/資格を流用しない。
- Project Viewerの広い読取り能力と、個々の処理で必要な項目の選択は区別する。処理の取得selectorを新たな権限承認gateとして扱わない。
- 秘密値をチャット、ログ、スクリーンショット、コマンド引数、Git、Knowledgeへ表示・保存しない。bulk exportや任意コマンドへ秘密を渡す操作を通常コマンドに追加しない。
- 認証発行、持続的bootstrap保存、資格入力/伝送、ネットワーク設定変更、本番公開はProject読取りの許可と別。具体方式の確認または本人の安全な入力が必要。
- 現在の平文bootstrap候補はRepo外・directory0700/file0600・ACLなし。同一macOSユーザーの別プロセスから隔離できない限界を明記する。
- Project新設・情報移動は行わない。連携は必要な最小処理をまず実装し、通常の読取り成功を1回確認する。成功後の故意失効・削除・再発行試験を要求しない。問題発生時に調査・修正する。秘密非出力・Project境界・書込み禁止を維持し、高影響変更のレビューと承認を省略しない。
- 2026-10-08の本人明示承認により、既存専用Identity/inbes.jp Viewerで無期限実運用とする。承認済み設定はClient Secret TTL0/利用上限0、Token TTL/Max TTL43200秒・上限20・Period0。発行の最終操作と安全な非表示入力は本人が行い、秘密の抽出・伝送による代行は行わない。成功後は資格を維持し、故意失効試験・撤去・再設定の受入サイクルを要求しない。

## Project Behavior and Operations

- Core business rules: トップは自社製品と商品化支援の2入口。自社製品側と商品化支援側のナビゲーションを分ける。
- Content boundary: 製品・実績・サービスは静的データと表示コンポーネントを分離し、将来microCMSへ置き換え可能にする。
- External integrations: 初期公開ではCMSを使用しない。フォーム送信はAstro UIとmixhost PHPを分離する。
- Deployment and rollback: GitHub Pagesは現行Review、`dev.inbes.jp`のCloudflare Pagesは導入予定のStaging、mixhostはProductionとする。Staging稼働開始まではGitHub Pagesを確認用として維持する。ビルド、リンク監査、差分確認は変更に応じて行い、問題時は直前の承認済みリリースへ戻せるようにする。
- Staging exposure: `dev.inbes.jp`はCloudflare Pagesの固定URLとし、Cloudflare Accessによる許可対象者限定、`noindex, nofollow`、本番フォーム送信先への非接続を必須とする。未構築・停止中の環境を稼働中と記録しない。
- Staging content: 外部確認へ出す内容は承認済みまたは確認依頼対象に限定する。未公開の顧客名、個人情報、秘密値、実運用の送信先を含めない。
- 変更箇所に応じた検証コマンド: `npm run build`、`npm run check:links`、`git diff --check`。標準ファイル検証には`python .agents/tools/validate_repository.py --root .agents --knowledge-only`を使用する。

## Design and Accessibility

- Brand OSの参照元はHACTACのINBES Brand OS。Web用の確定値は`design-system/`で管理する。
- 本文18px、line-height 1.6、90%幅の階層別コンテナを基本とする。写真比率は用途別に製品カード16:9、事例・分野カード3:2、HERO固定高を使い分ける。
- 見出し階層、画像alt、キーボード操作、フォーカス表示、レスポンシブ表示を公開前に確認する。

## Knowledge Candidate Automation

再利用可能な知見を案件内で記録する場合は、次の条件を確認する。

- 複数案件や類似案件へ適用できるパターン、失敗防止策、判断、教訓である
- 事実・推測・仮説を分離できる
- 顧客名、個人情報、秘密値、実運用URL、内部識別子を除外できる
- 再現可能な根拠と適用条件・限界を記録できる

条件を満たす知見は、`.agents/knowledge/`へ`candidate`状態で記録できる。

候補から`approved`以降への状態変更、共通知見や標準への昇格、共通標準Repoへの送信は自動で行わない。独立レビューとHuman Approvalが必要である。

## Standard Exceptions

`.agents/STANDARD_OVERRIDES.md`は旧版の例外の履歴として参照する。明示的な案件固有の制限と公開待ち指示を維持する。

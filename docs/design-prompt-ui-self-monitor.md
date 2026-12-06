# デザイン指示プロンプト: thoth 自身の監視（#72）

Claude のチャットで「thoth — アプリ管理 UI プロトタイプ」に出した指示の記録。

## 1回目

thoth 自身（組み込みアプリ「THOTH」: backend / frontend）を、LOGS / ERRORS / RESOURCES の各画面で管理対象アプリと同じように監視できるようにしたいので、デザインを修正してください。変更点:

1. 3画面のアプリ一覧・絞り込み・ログ一覧に THOTH が 1 アプリとして並ぶ（services は backend / frontend）。一覧の先頭に固定し、アプリ名の横に控えめな「組み込み」バッジ（監視専用の意味）を付ける。
2. THOTH は APPS 画面・ダッシュボード・一括操作・START/STOP/RESTART の対象外なので、それらには出さない。LOGS / ERRORS / RESOURCES では「APPS で確認」リンクも出さない。
3. RESOURCES で frontend の PID を取得できないとき（npm run dev を手で起動した場合など）は、既存の unavailable と同じ見た目で「PID を取得できません」と表示する。
4. デモ用スイッチに「THOTH の frontend の PID を取得できない」を追加する。ダミーデータとして THOTH の backend.log / frontend.log、ERROR 検知 1 件、CPU・メモリのグラフも用意する。既存の見た目・文言は変えない。

## 2回目

「PID 不明」バッジの案で問題ない。追加で、THOTH の repository は nosetech/thoth。THOTH の検知の AI 分析からも「issue を作成」できるように、THOTH に repository が設定されている扱いに修正する。

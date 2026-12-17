> **ESP32-S2 Mini port (LOLIN S2 Mini / ESP32-S2FN4R2)**
> このフォークは ESP32-S2 Mini 向けに移植されています。フラッシュ手順・要件・検証済み構成は
> [docs/s2-mini-port.md](docs/s2-mini-port.md) と [README.md](README.md) を参照してください。
> 以下は元の ESP32-S3 向け説明です（参考として残しています）。
>
> This fork targets the ESP32-S2 Mini. For S2 Mini flashing, requirements and verified configuration see
> [docs/s2-mini-port.md](docs/s2-mini-port.md) and [README.md](README.md).
> The text below is the original ESP32-S3 documentation, kept for reference.

# 実機検証チェックリスト（2026-12-15 02:00 JST 更新）

## 01:48 JST 追記: 対象個体3台ともアカウント未連携で確定

- [x] FW 20.1.1の2台は完全オフラインで、アカウントと
      紐づけたことはない（かずま確認）
- [x] ゼルダモデルもオフラインでアカウント連携したことはない
      （かずま確認）
- つまり23.0.1以下の3台ともフレンドキャッシュ無しで、
  かずま自身の個体にbedROP対象になるものはない。
  不可視の理由はこれで確定寄り（広告のNSA IDを本体の
  フレンドキャッシュと照合して表示判定しているため）
- ツールの対象は「キャッシュ済みフレンドがいる本体」の
  ユーザー。残る実機確認は23.6.0個体での参加テスト
  （join→認証→UDP中継→パック配信）のみ

## 01:35 JST 追記: ホスト側は正常、ゼルダ側だけ不可視

- [x] 広告修正2件（ActionFrame BSSIDをbroadcastへ、802.11
      シーケンス番号を進めるため2秒ごとにフレーム再セット）を
      入れた版で、オンライン経験のあるFW 23.6.0個体
      （Minecraft 26.62）のフレンド欄に「BedrockLDN」が
      参加ボタン付きで表示された（かずま写真確認）
- [ ] ゼルダモデル（FW 23.0.1、Minecraft 26.62）では依然不可視。
      ホスト／広告／advertiseDataは正常側に寄り、残る差は
      ゼルダ側のユーザー／フレンドキャッシュ／アカウント状態
- [ ] join→認証→UDP中継→パック配信は未検証。23.6.0個体で
      参加テストすれば切り分けられるが、bedROP対象は
      FW 23.0.1以下で、作者はワールドのバックアップと
      クラッシュ可能性を警告している。やるならバックアップ後、
      参加→抜ける→グローバルリソースパック確認→無効化／削除まで。
      Playを押してペイロードランナーを起動しない
- 次の候補: 23.6.0個体での参加テストのみ
  （01:48追記のとおり、ゼルダ／20.1.1の確認は済み）
- ゼルダモデル（FW 23.0.1）はフレンド同期のためでもオンラインに出さない

## 今夜の到達点（2026-12-15 01:18 JST）

- [x] Switch 1からバージョン合わせし、ゼルダモデルSwitch 2の
      Minecraftが26.62で揃った（かずま確認）
- [x] ESP32ファームを実ビルド・書き込みし、ホスティングが起動した
- [x] dry-run成功（advertiseData 240 bytes表示）
- [x] BDS 1.26.62.1起動、ホスティング到達
- [x] 広告送信確認: `adv_tx` 103→203、`adv_selfcheck_ok=1`、
      `ap_running=1`
- [ ] ワールド可視化: 未達。Minecraftのフレンド欄に出ず、
      `sta_connected=0` / `auth_req=0` のまま
- 最有力候補: ゼルダモデルはずっとオフラインのため、
  フレンドキャッシュ不在。bedROPldn READMEも「本体にキャッシュ済みの
  フレンドが最低1人」「本体と同じNintendo Accountでnxapi認証」を
  前提にしている
  出典: https://github.com/Belopode/bedROPldn/
- 次の切り分け（オンラインに出ない）:
  1. ゼルダモデルで、Minecraftで使うユーザーのフレンド一覧が
     オフラインのまま表示されるか確認する
     （表示されなければキャッシュ不在で確定寄り）
  2. nxapiで認証したアカウントが、その本体・そのユーザーと
     同じNintendo Accountか確認する
  3. オンライン経験のある別Switch 2で「見えるかだけ」確認する場合は、
     その個体のMinecraftバージョン差で見えない可能性も残る
- ゼルダモデル（FW 23.0.1）はフレンド同期のためでもオンラインに出さない

前提: Windows側CLI＋LDNセッション層＋ESP32ファーム試作まで実装済み
（ホストテスト57件合格）。以下は当初の3段階手順（記録用）。

## 1. Minecraftを26.62ちょうどにする（Switch 1から）

- [ ] 先にSwitch 1側のMinecraftバージョンを確認する
  - **26.62ちょうど** → そのまま次へ
  - 26.62より上 → **止める**。合わせると行き過ぎて戻せない
  - 26.62より下 → Switch 2側を上げても26.62に届かないので止める
- [ ] 両本体ともオンラインに出ない状態にする（オンライン更新は絶対にしない）
- [ ] Switch 1: Minecraftアイコン → ＋ボタン →「ソフトウェアの更新」
      →「近くの人とバージョンを合わせる」でグループ作成
- [ ] Switch 2: 同じくMinecraftアイコンから「近くの人とバージョンを合わせる」で参加
- [ ] 終了後、Switch 2側のMinecraftが**26.62**になっているか確認

※ Switch 1なしで26.62ちょうどへ上げる方法は現時点で未確立。
  この段階だけはSwitch 1を使う前提（2026-12-14 かずま決定）。

## 2. ESP32ファームの実ビルド・書き込み

- [ ] ESP-IDF **v6.1.x**（内部Wi-Fi APIのABI固定のため）
- [ ] ESP32-S3を**ネイティブUSB側**ソケットで接続し、COMポートを確認
- [ ] firmware/ で実行:

  ```
  idf.py set-target esp32s3
  idf.py build
  idf.py -p COMx flash
  ```

- [ ] ビルドエラーが出たら、最初のエラー行だけ送る（全部貼らなくてOK）

※ この環境にESP-IDFが無く、実ビルドは未実施。構文チェックと
  C/Pythonフレーム出力一致までは確認済み。

## 3. ホスティング実機テスト

用意するもの（同梱なし・各自取得）:
- [ ] フレンドのNSA ID（16桁hex、本体にキャッシュ済みのフレンド1人以上）
- [ ] Switch 1のprod.keys（パス指定のみ。中身はくまに送らない）
- [ ] ワールド＋リソースパック（bedROP v1.1.0 / bedROPldnリリースから）
- [ ] `pip install pyserial ldn`

まず前提チェックだけ（dry-run）:

```
cd host
python -m bedrop_host --nsa-id <16桁hex> --prod-keys <パス> --dry-run
```

通ったらホスティング:

```
python -m bedrop_host --nsa-id <16桁hex> --prod-keys <パス> ^
    --world-dir <ワールドフォルダ> --serial-port COMx
```

- [ ] BDS起動 → RakNet pong応答 → advertiseData構築が表示される
- [ ] ESP32接続 → LDNセッション開始（広告・join認証待ち）になる
- [ ] Switch 2のMinecraftでLocal Wirelessを開き、ワールドが見える
- [ ] 参加できて、参加者表示（名前・MAC・IP）が出る
- [ ] パック受信後ワールドを抜け、グローバルリソースパックに入っている
- [ ] 終了はCtrl+C（広告停止・deauth・BDS停止まで自動）

止まったら: どのチェック項目まで進んだか＋表示されたエラー文を送る。
prod.keysの中身・NSA IDの実値は送らなくてOK。

## 未検証のまま残る点

- protocol 3でmaster_key_12を使う鍵導出の正しさ（参照実装準拠、実機未検証）
- Minecraftが広告レイアウト／チャレンジの流れを受け付けるか
- パック配信バースト時のUDP中継スループット
- bedROP自体はFS未移植でkaiHEN未到達（価値は入口の温存）

## 2026-12-15 朝メモ: Minecraft経由FSアクセスのデモ主張

- byizmysh投稿（2026-12-15 02:31 JST）: Civ7用スクリプトを
  Qwen 4で適応し、Minecraft経由でSwitch 2のファイルシステムに
  アクセスするデモが出た、SuperNag組に特に嬉しい、まだデモのみ、
  自分のMinecraft到着待ちで未検証
  出典: https://x.com/byizmysh/status/2132529019589374362
- 返信では「自分の版を後で出す」という主張（kayvzXD）もあるが、
  公開物・再現性は未確認。FSが本当に通ればMinecraft入口が
  kaiHEN方向へ開ける可能性は上がるが、かずまの≤23.0.1機3台に
  フレンドキャッシュが無い点は変わらない
- 含意: 23.6.0機での参加〜パック配信テストの価値は上がる一方、
  急いで対象機をオンラインに出す理由にはならない。次回判断は
  「今夜パイプライン検証」か「FS続報待ち」か

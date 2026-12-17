> **ESP32-S2 Mini port (LOLIN S2 Mini / ESP32-S2FN4R2)**
> このフォークは ESP32-S2 Mini 向けに移植されています。フラッシュ手順・要件・検証済み構成は
> [docs/s2-mini-port.md](docs/s2-mini-port.md) と [README.md](README.md) を参照してください。
> 以下は元の ESP32-S3 向け説明です（参考として残しています）。
>
> This fork targets the ESP32-S2 Mini. For S2 Mini flashing, requirements and verified configuration see
> [docs/s2-mini-port.md](docs/s2-mini-port.md) and [README.md](README.md).
> The text below is the original ESP32-S3 documentation, kept for reference.

# AuthResponse 全フィールド比較（2026-12-16 実機バグ修正4）

参照: kinnay/LDN `ldn/__init__.py`（KeyDerivation / AuthenticationFrame /
ChallengeResponse / APNetwork）、Belopode/bedROPldn `bedrock_ldn/host.py`。
定数値はここに書かない（実行時に利用者の ldn パッケージから読む方針維持）。

| 項目 | 参照実装 | 本実装 | 判定 |
|---|---|---|---|
| protocol / version / platform | 3 / 4 / OUNCE | 3 / 4 / OUNCE | 一致 |
| master key 選択 | protocol3→master_key_12 | 同左 | 一致（要求復号成功で裏付け） |
| auth key 導出 | data source、入力=client_random | 同左 | 一致（要求復号成功） |
| GCM nonce / AAD / tag位置 | header[:12] / header / header直後 | 同左 | 一致 |
| header 各フィールド | ver, size lo/hi, status, is_response=1, format=1, pad2, NetworkId(LE), server/client random | 同左（versionはネットワーク側の4に統一） | 一致 |
| payload | platform + pad 0x83 + challenge 0x100 | 同左 | 一致 |
| challenge flags/nonce/device_id/host/unk/unk_host | 2 / echo / client / host random / echo / 0 | 同左 | 一致 |
| challenge HMAC | key=challenge_key、範囲=body(0x30以降)、格納0x04 | 同左 | 一致（要求HMAC検証成功） |
| participant 登録 | index=空き先頭、IP=.index+1、nonce更新 | aid=1、IP=.2、nonce更新 | 一致 |
| 広告 V2 participant | connectedのみ48B、index/platform/name | 同左 | 一致 |
| 応答タイミング | 登録はメモリ内のみ、応答は即時（広告は100msループ） | 旧: 応答前にUSBコマンド2回（各ACKがserial read timeout 200ms待ち）→約560ms遅延 | **差分→修正** |
| serial 読み取り | (Linux側は対象外) NX2: timeout 0.1 | 旧: read(4096)+timeout0.2 で毎回最大200ms遅延 | **差分→修正（1byte+in_waiting drain）** |
| 応答再送 | 参照は無し、NX2実績は300ms後1回 | 300ms後1回を追加 | NX2方式採用 |
| 切断直後の再送要求 | — | 旧: non-associatedとして無視 | **修正（5秒以内はslot復元して応答）** |

結論: 暗号・フィールド内容に差分なし（要求のGCM復号とchallenge HMAC検証が
成功している時点で鍵導出は正しい）。残る差分は応答までの遅延と、
切断イベントのキュー追い越しによる再送要求の握り潰しだった。

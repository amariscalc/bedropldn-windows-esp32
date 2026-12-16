"""LDN session layer: advertisement, join auth, key installation.

Adapted from kazuma's own NX2 Esp32RadioBackend orchestration
(nx2-windows-esp32/host/nx2esp/radio_backend.py, self-written),
retargeted from qlaunch/LCS to Minecraft local wireless:

- local_comm_id / scene / passphrase from constants.py
  (bedROPldn-documented interoperability constants)
- application_data is the 240-byte Minecraft advertiseData
  (advertise.build_advertise_data)
- advertisement LDN version 4 (Switch 2 host), security prod,
  protocol 3 form: AES-GCM encryption with the V2 info layout
  (the reference LDN implementation selects AES-GCM whenever
  protocol != 1; AES-CTR/V1 is protocol 1 only)
- authentication frames likewise use the protocol 3 AES-GCM form
- data key derived from server_random + Minecraft passphrase
- challenge token is host-chosen and carried in the advertisement;
  a joining station must echo it in its challenge request

Unverified on real hardware: participant name/app_version
expectations and the full join flow.
Secret extraction is separate (see secrets.py): prod.keys
plus the user's installed ldn package constants.
"""

from __future__ import annotations

import hashlib
import logging
import random
import secrets as _secrets
import socket
import struct
import threading
import time
from collections.abc import Callable

from . import esp_link, ldn_protocol as ldn
from .constants import (
    APP_VERSION,
    LDN_PASSPHRASE,
    LDN_VERSION_SWITCH2,
    LOCAL_COMMUNICATION_ID,
    MAX_PARTICIPANTS,
    SCENE_ID,
    format_mac,
)
from .secrets import LdnSecrets

LOG = logging.getLogger("bedrop_ldn_session")

ETH_P_OUI = 0x88B7
ETH_P_ARP = 0x0806

# Promiscuous filter flags (firmware/main/promisc.h)
PROMISC_F_TODS0_DATA = 0x01
PROMISC_F_TODS1_DATA = 0x02
PROMISC_F_MGMT = 0x04


class LdnSession:
    """Minecraft LDN access-point behavior on top of Esp32Link."""

    def __init__(
        self,
        link: esp_link.Esp32Link,
        secrets_obj: LdnSecrets,
        advertise_data: bytes,
        *,
        channel: int = 6,
        host_name: bytes = b"BedrockLDN",
        on_station_authenticated: Callable[[str, bytes, str], None] | None = None,
        on_station_left: Callable[[bytes], None] | None = None,
    ) -> None:
        if channel not in (1, 6, 11):
            raise ValueError(
                f"ESP32-S3 supports 2.4GHz channels 1/6/11: {channel}")
        if len(advertise_data) != 240:
            raise ValueError("advertise_data must be 240 bytes")
        self.link = link
        self.channel = channel
        self.band = 2
        self.kd = ldn.LdnKeyDerivation(secrets_obj, protocol=3)
        if getattr(secrets_obj, "master_key_12", None) is None:
            LOG.warning(
                "prod.keys has no master_key_12; protocol 3 key "
                "derivation falls back to master_key_00 and the "
                "Switch 2 will not be able to decrypt the "
                "advertisement (world invisible). Use a prod.keys "
                "that includes master_key_12.")
        self.host_name = host_name
        self.on_station_authenticated = on_station_authenticated
        self.on_station_left = on_station_left

        self.ssid_bytes = _secrets.token_bytes(16)
        self.ssid_hex = self.ssid_bytes.hex()
        self.server_random = _secrets.token_bytes(16)
        self.data_key = self.kd.derive_data_key(
            self.server_random, LDN_PASSPHRASE)
        self.challenge_token = random.randint(1, 0xFFFFFFFFFFFFFFFF)
        self.host_device_id = random.randint(1, 0xFFFFFFFFFFFFFFFF)
        self.network_id = random.randint(2, 127)
        self.host_ip = f"169.254.{self.network_id}.1"
        self.advert_nonce = random.randint(0, 0xFFFFFFFF)

        self.advertise_data = advertise_data
        self.accept_policy = ldn.ACCEPT_ALL
        self.participants = [
            ldn.ParticipantInfo() for _ in range(MAX_PARTICIPANTS)]
        self.stations_by_mac: dict[bytes, int] = {}
        self.authed_macs: set[bytes] = set()
        self.ap_mac = b"\x00" * 6
        self._seq_id = 0
        self._lock = threading.Lock()
        self._started = False
        self._join_enabled = False
        self._auth_seen: dict[tuple[bytes, bytes], float] = {}
        self._recently_removed: dict[bytes, tuple[int, float]] = {}
        self._arp_resend_stop = threading.Event()
        self._adv_interval_ms = 100
        # Diagnostics: distinguishes "advertisement never accepted"
        # (adv_set only) from "seen but join/auth failing".
        self.stats = {
            "adv_set": 0, "adv_set_fail": 0,
            "adv_tx": 0, "ap_running": 0, "stats_poll_fail": 0,
            "adv_selfcheck_ok": 0, "adv_selfcheck_fail": 0,
            "adv_frame_len": 0,
            "sta_connected": 0, "sta_disconnected": 0,
            "eth_rx": 0, "eth_rx_88b7": 0, "eth_rx_arp": 0,
            "raw_rx": 0, "auth_req": 0, "auth_ok": 0,
            "auth_reject": 0, "auth_unparsable": 0,
        }
        self._stats_stop = threading.Event()
        self._adv_stop = threading.Event()

    # -- lifecycle ------------------------------------------------------

    def attach(self) -> None:
        """Route Esp32Link events into this session.

        Esp32Link takes on_event at construction; if the link was
        built without one (or for this session), call attach()
        before start(). UDP datagram events are handled inside
        Esp32Link and never reach here.
        """
        self.link._on_event = self.handle_event

    def start(self, *, enable_join: bool = True) -> None:
        info = self.link.hello_info()
        self.ap_mac = info["ap_mac"]
        LOG.info("ESP32 fw=%s ap_mac=%s chip=%s",
                 info["fw_version"], format_mac(self.ap_mac), info["chip_model"])
        self.participants[0] = ldn.ParticipantInfo(
            ip_address=self.host_ip,
            mac_address=self.ap_mac,
            connected=True,
            name=self.host_name,
            app_version=APP_VERSION,
            platform=ldn.PLATFORM_OUNCE,
        )
        status = self.link.ap_start(
            self.channel,
            self.ssid_hex.encode("ascii"),
            socket.inet_aton(self.host_ip),
        )
        if status != 0:
            raise RuntimeError(f"AP_START failed: status {status}")
        self._started = True
        self._send_advertisement()
        threading.Thread(target=self._stats_loop, name="ldn-stats",
                         daemon=True).start()
        threading.Thread(target=self._adv_refresh_loop,
                         name="ldn-adv-refresh", daemon=True).start()
        LOG.info("LDN AP LIVE ch=%d host_ip=%s", self.channel, self.host_ip)
        if enable_join:
            self.enable_join()

    def stop(self) -> None:
        self._stats_stop.set()
        self._adv_stop.set()
        self._arp_resend_stop.set()
        if not self._started:
            return
        for mac in list(self.authed_macs):
            try:
                frame = self._eth_frame(
                    mac, ETH_P_OUI,
                    ldn.encode_disconnect_frame(
                        ldn.DISCONNECT_NETWORK_DESTROYED))
                self.link.eth_tx(frame)
            except Exception:
                pass
        for name, fn in (("stop_advertisement",
                          self.link.stop_advertisement),
                         ("ap_stop", self.link.ap_stop)):
            try:
                fn()
            except Exception as exc:
                LOG.warning("%s failed during stop: %s", name, exc)
        self._started = False
        self._join_enabled = False

    # -- advertisement ----------------------------------------------------

    def set_advertise_data(self, data: bytes) -> None:
        if len(data) != 240:
            raise ValueError("advertise_data must be 240 bytes")
        with self._lock:
            self.advertise_data = data
            self.advert_nonce = (self.advert_nonce + 1) & 0xFFFFFFFF
        self._send_advertisement()

    def _next_seq_id(self) -> int:
        with self._lock:
            self._seq_id = (self._seq_id + 1) & 0xFFF
            return self._seq_id

    def build_advertisement_frame(self) -> bytes:
        """Full 802.11 action frame carrying the Minecraft world."""
        with self._lock:
            num_part = sum(1 for p in self.participants if p.connected)
            nonce4 = struct.pack(">I", self.advert_nonce)
            info = ldn.encode_advertisement_info_v2(
                server_random=self.server_random,
                security_mode=ldn.SECURITY_MODE_PROD,
                accept_policy=self.accept_policy,
                band=self.band,
                channel=self.channel,
                max_participants=MAX_PARTICIPANTS,
                num_participants=num_part,
                participants=self.participants,
                application_data=self.advertise_data,
                challenge=self.challenge_token,
                app_version=APP_VERSION,
            )
            body = ldn.encode_advertisement_action_gcm(
                self.kd,
                local_comm_id=LOCAL_COMMUNICATION_ID,
                scene_id=SCENE_ID,
                ssid=self.ssid_bytes,
                version=LDN_VERSION_SWITCH2,
                nonce4=nonce4,
                plaintext=info,
            )
        return ldn.build_action_frame(
            self.ap_mac, body, self._next_seq_id())

    def _selfcheck_advertisement(self, frame: bytes) -> None:
        """Decode our own advertisement as a receiver would.

        Proves the frame is self-consistent (key derivation, GCM
        tag, layout, application data). It cannot prove the
        console accepts it or that Minecraft shows the world
        (friend-cache filtering happens inside the game and is
        invisible in these counters).
        """
        try:
            decoded = ldn.decode_advertisement_action_gcm(
                self.kd, frame[24:])
            plaintext = decoded["plaintext"]
            app_size = struct.unpack_from(
                ">H", plaintext, len(plaintext) - 242)[0]
            if (decoded["local_comm_id"] != LOCAL_COMMUNICATION_ID
                    or decoded["scene_id"] != SCENE_ID
                    or decoded["version"] != LDN_VERSION_SWITCH2
                    or app_size != len(self.advertise_data)
                    or plaintext[-240:] != self.advertise_data):
                raise ValueError("advertisement field mismatch")
        except Exception as exc:
            self.stats["adv_selfcheck_fail"] += 1
            LOG.warning("advertisement self-check FAILED: %s", exc)
            return
        self.stats["adv_selfcheck_ok"] += 1
        LOG.info("advertisement self-check ok frame_len=%d",
                 len(frame))

    def _send_advertisement(self) -> None:
        if not self._started:
            return
        frame = self.build_advertisement_frame()
        self.stats["adv_frame_len"] = len(frame)
        self._selfcheck_advertisement(frame)
        # ESP32 repeats autonomously; retry once on timeout, then
        # keep the previous frame (NX2 field lesson).
        for attempt in (1, 2):
            try:
                self.link.set_advertisement(
                    frame, interval_ms=self._adv_interval_ms)
                self.stats["adv_set"] += 1
                return
            except Exception as exc:
                self.stats["adv_set_fail"] += 1
                LOG.warning("set_advertisement failed (attempt %d/2): %s",
                            attempt, exc)

    # -- join -------------------------------------------------------------

    @property
    def join_enabled(self) -> bool:
        return self._join_enabled

    def enable_join(self) -> None:
        """Install the session data key and start frame capture.

        Pairwise keys are firmware-authoritative (queued at
        assoc-req seen, as in NX2); the host installs only the
        group/data key here.
        """
        self._join_enabled = True
        self.link.set_data_key(self.data_key)
        self.link.set_promiscuous(
            True,
            PROMISC_F_TODS0_DATA | PROMISC_F_TODS1_DATA | PROMISC_F_MGMT)
        LOG.info("join enabled: data key installed, capture on")

    # -- events -----------------------------------------------------------

    def handle_event(self, type_: int, payload: bytes) -> None:
        if type_ == esp_link.EVT_STA_CONNECTED:
            self._on_sta_connected(payload)
        elif type_ == esp_link.EVT_STA_DISCONNECTED:
            self._remove_station(payload[:6])
        elif type_ == esp_link.EVT_ETH_RX:
            self._on_eth_rx(payload)
        elif type_ == esp_link.EVT_RAW_RX:
            self._on_raw_rx(payload)

    def _on_sta_connected(self, payload: bytes) -> None:
        if len(payload) < 7:
            return
        self.stats["sta_connected"] += 1
        mac, aid = payload[:6], payload[6]
        with self._lock:
            self.stations_by_mac[mac] = aid
        LOG.info("station associated mac=%s aid=%d", format_mac(mac), aid)
        if not self._join_enabled:
            LOG.warning("station associated in advertise-only mode")

    def _on_eth_rx(self, payload: bytes) -> None:
        self.stats["eth_rx"] += 1
        if len(payload) < 14:
            return
        src = payload[6:12]
        (eth_proto,) = struct.unpack(">H", payload[12:14])
        body = payload[14:]
        if eth_proto == ETH_P_OUI:
            self.stats["eth_rx_88b7"] += 1
            if self._join_enabled:
                self._handle_auth_frame(src, body)
        elif eth_proto == ETH_P_ARP:
            self.stats["eth_rx_arp"] += 1
            self._handle_arp(src, body)

    def _on_raw_rx(self, payload: bytes) -> None:
        self.stats["raw_rx"] += 1
        if len(payload) < 2 or not self._join_enabled:
            return
        frame = payload[2:]
        parsed = ldn.unpack_ccmp_data_frame(frame, self.data_key)
        if parsed is None and len(frame) > 4:
            parsed = ldn.unpack_ccmp_data_frame(frame[:-4], self.data_key)
        if parsed is None:
            return
        _a1, a2, _a3, _tods, _fromds, eth_proto, body = parsed
        if eth_proto == ETH_P_OUI:
            LOG.info("0x88B7 via promiscuous fallback from %s",
                     format_mac(a2))
            self._handle_auth_frame(a2, body)
        elif eth_proto == ETH_P_ARP and a2 in self.authed_macs:
            self._handle_arp(a2, body)

    # -- authentication -----------------------------------------------------

    def _handle_auth_frame(self, src_mac: bytes, data: bytes) -> None:
        if len(data) < 6 or data[:3] != b"\x00\x22\xaa":
            return
        if data[3:6] == b"\x01\x03\x00":
            LOG.info("LDN disconnect frame from %s", format_mac(src_mac))
            self._remove_station(src_mac)
            return
        if data[3:5] != b"\x01\x02":
            return

        now = time.monotonic()
        dedup_key = (src_mac, hashlib.sha256(data).digest())
        with self._lock:
            last = self._auth_seen.get(dedup_key)
            self._auth_seen[dedup_key] = now
            if len(self._auth_seen) > 64:
                self._auth_seen = {
                    k: v for k, v in self._auth_seen.items()
                    if now - v < 60}
        # Only suppress the near-instant duplicate that the
        # promiscuous fallback can produce alongside EVT_ETH_RX.
        # The console resends its AuthRequest after 700 ms when it
        # has not accepted a response (LDN protocol doc); a longer
        # dedup window would swallow those retries and the console
        # gives up and deauths (field log 2026-12-16).
        if last is not None and now - last < 0.15:
            return

        try:
            req = ldn.decode_auth_frame(data, self.kd)
        except Exception:
            self.stats["auth_unparsable"] += 1
            LOG.warning("unparsable LDN auth frame from %s (%d bytes)",
                        format_mac(src_mac), len(data))
            return
        if req.is_response:
            return
        self.stats["auth_req"] += 1
        LOG.info("LDN AuthRequest from %s ver=%d user=%r plat=%d "
                 "app_version=%d auth_format=%d frame_len=%d "
                 "associated=%s already_authed=%s",
                 format_mac(src_mac), req.version, req.username,
                 req.platform, req.app_version, req.auth_format,
                 len(data),
                 src_mac in self.stations_by_mac,
                 src_mac in self.authed_macs)
        if src_mac not in self.stations_by_mac:
            # Disconnect events jump the event queue, so a queued
            # AuthRequest retry can be processed after removal
            # even though it was sent while associated (field log
            # 2026-12-16: station removed, then 4 retries ignored
            # as non-associated). If this station was removed
            # moments ago, restore its slot and answer; a truly
            # deauthed station simply will not hear the response.
            recent = self._recently_removed.get(src_mac)
            if recent is not None and now - recent[1] < 5.0:
                LOG.warning("AuthRequest from recently-removed %s; "
                            "restoring slot %d and answering",
                            format_mac(src_mac), recent[0])
                with self._lock:
                    self.stations_by_mac[src_mac] = recent[0]
            else:
                LOG.warning("ignoring AuthRequest from "
                            "non-associated %s", format_mac(src_mac))
                return

        status = ldn.AUTH_SUCCESS
        chal_resp = b""
        if req.version not in (2, 3, 4):
            status = ldn.AUTH_INVALID_VERSION
        elif (req.local_comm_id != LOCAL_COMMUNICATION_ID
              or req.scene_id != SCENE_ID
              or req.ssid != self.ssid_bytes
              or req.server_random != self.server_random):
            status = ldn.AUTH_MALFORMED_REQUEST
        elif req.version >= 3:
            if not req.challenge:
                status = ldn.AUTH_CHALLENGE_FAILURE
            else:
                try:
                    creq = ldn.decode_challenge_request(
                        req.challenge, self.kd.challenge_key)
                    LOG.info("LDN challenge flags=%d p=%d q=%d "
                             "unk_nonzero=%s token_ok=%s",
                             creq.flags, creq.p, creq.q,
                             any(creq.unk),
                             creq.token == self.challenge_token)
                    if creq.token != self.challenge_token:
                        status = ldn.AUTH_CHALLENGE_FAILURE
                    else:
                        chal_resp = ldn.encode_challenge_response(
                            self.kd.challenge_key,
                            nonce=creq.nonce,
                            device_id_client=creq.device_id,
                            device_id_host=self.host_device_id,
                            unk_client=creq.unk)
                except Exception:
                    status = ldn.AUTH_CHALLENGE_FAILURE

        # Register the participant in memory BEFORE the response
        # (reference host does the same), but do NOT issue any
        # blocking USB command before the AuthResponse goes out.
        # Field log 2026-12-16: set_peer_arp + set_advertisement
        # before the response, each ACK delayed by the serial
        # read timeout, pushed the response to ~560 ms after the
        # request; the console retries at 700 ms and deauths
        # (2203-0066). NX2's proven order is response first
        # (immediately, plus one resend after 300 ms), then
        # peer-ARP/advertisement registration.
        handler_started = time.monotonic()
        first_auth = src_mac not in self.authed_macs
        peer_ip = None
        aid = None
        if status == ldn.AUTH_SUCCESS:
            aid = self.stations_by_mac.get(src_mac)
            if aid is None or aid >= MAX_PARTICIPANTS:
                return
            peer_ip = f"169.254.{self.network_id}.{aid + 1}"
            if first_auth:
                with self._lock:
                    self.authed_macs.add(src_mac)
                    self.participants[aid] = ldn.ParticipantInfo(
                        ip_address=peer_ip,
                        mac_address=src_mac,
                        connected=True,
                        name=req.username[:32],
                        app_version=req.app_version,
                        platform=req.platform,
                    )
                    self.advert_nonce = (
                        self.advert_nonce + 1) & 0xFFFFFFFF

        resp = ldn.encode_auth_response(
            version=LDN_VERSION_SWITCH2,
            status_code=status,
            local_comm_id=LOCAL_COMMUNICATION_ID,
            scene_id=SCENE_ID,
            ssid=self.ssid_bytes,
            server_random=self.server_random,
            client_random=req.client_random,
            platform=ldn.PLATFORM_OUNCE,
            challenge_resp=chal_resp,
            # Mirror the request's auth format (format=1 AES-GCM
            # confirmed on hardware 2026-12-16, frame_len=962).
            key_derivation=(self.kd if req.auth_format
                            == ldn.AUTH_FORMAT_AES_GCM else None),
        )
        frame = self._eth_frame(src_mac, ETH_P_OUI, resp)
        try:
            tx_status = self.link.eth_tx(frame)
            LOG.info("LDN AuthResponse -> %s status=%d eth_tx_rc=%s "
                     "resp_len=%d handler_ms=%d",
                     format_mac(src_mac), status, tx_status,
                     len(frame),
                     int((time.monotonic() - handler_started) * 1000))
        except Exception as exc:
            LOG.warning("LDN AuthResponse eth_tx failed: %s", exc)
        if status == ldn.AUTH_SUCCESS:
            # One resend after 300 ms (NX2 field-proven): covers a
            # first frame dropped by the driver without waiting
            # for the console's 700 ms retry. Skipped if the
            # station has since left.
            def _resend() -> None:
                time.sleep(0.3)
                if src_mac not in self.authed_macs:
                    return
                try:
                    self.link.eth_tx(frame)
                    LOG.info("LDN AuthResponse resend -> %s",
                             format_mac(src_mac))
                except Exception as exc:
                    LOG.warning("LDN AuthResponse resend failed: %s",
                                exc)
            threading.Thread(target=_resend, name="auth-resp-resend",
                             daemon=True).start()

        if status != ldn.AUTH_SUCCESS:
            self.stats["auth_reject"] += 1
            LOG.warning("rejected LDN station %s status=%d",
                        format_mac(src_mac), status)
            return
        if not first_auth:
            # Retry from an already-authorized station: the
            # response above is enough; do not re-register,
            # re-count, or spawn another ARP resend loop.
            LOG.info("LDN AuthRequest retry from authorized %s; "
                     "response resent", format_mac(src_mac))
            return

        # Blocking registration commands now that the response is
        # out: peer ARP in firmware, then advertisement carrying
        # the participant/IP (console reads its IP from it).
        try:
            self.link.set_peer_arp(socket.inet_aton(peer_ip), src_mac)
        except Exception as exc:
            LOG.warning("set_peer_arp failed: %s", exc)
        self._send_advertisement()

        arp_reply = ldn.build_arp_reply_eth(
            self.ap_mac, self.host_ip, src_mac, peer_ip)
        try:
            self.link.eth_tx(arp_reply)
        except Exception as exc:
            LOG.warning("proactive ARP eth_tx failed: %s", exc)
        self._arp_resend_stop.clear()
        threading.Thread(target=self._arp_resend_loop,
                         args=(arp_reply,), name="arp-resend",
                         daemon=True).start()
        self.stats["auth_ok"] += 1
        LOG.info("LDN station authorized %s -> %s",
                 format_mac(src_mac), peer_ip)
        if self.on_station_authenticated is not None:
            self.on_station_authenticated(
                peer_ip, src_mac,
                req.username.decode("utf-8", errors="replace"))

    def _arp_resend_loop(self, arp_reply: bytes) -> None:
        for i in range(100000):
            interval = 1.0 if i < 5 else 10.0
            if self._arp_resend_stop.wait(interval):
                return
            try:
                self.link.eth_tx(arp_reply)
            except Exception:
                return

    def _handle_arp(self, src_mac: bytes, payload: bytes) -> None:
        req = ldn.parse_arp_request(payload)
        if req is None:
            return
        sha, spa, tpa = req
        if tpa == self.host_ip:
            reply = ldn.build_arp_reply_eth(
                self.ap_mac, self.host_ip, sha, spa)
            try:
                self.link.eth_tx(reply)
            except Exception as exc:
                LOG.warning("ARP reply eth_tx failed: %s", exc)

    def _remove_station(self, mac: bytes) -> None:
        self._arp_resend_stop.set()
        with self._lock:
            aid = self.stations_by_mac.pop(mac, None)
            if aid is not None:
                self._recently_removed[mac] = (aid, time.monotonic())
            was_authed = mac in self.authed_macs
            self.authed_macs.discard(mac)
            if aid is not None and aid < len(self.participants):
                self.participants[aid] = ldn.ParticipantInfo()
            self.advert_nonce = (self.advert_nonce + 1) & 0xFFFFFFFF
        if aid is None:
            return
        self._send_advertisement()
        LOG.info("station removed mac=%s slot=%d", format_mac(mac), aid)
        if was_authed and self.on_station_left is not None:
            self.on_station_left(mac)

    def stats_line(self) -> str:
        return " ".join(f"{k}={v}" for k, v in self.stats.items())

    def _poll_firmware_stats(self) -> None:
        get_stats = getattr(self.link, "get_stats", None)
        if get_stats is None:
            return
        try:
            fw = get_stats()
        except Exception as exc:
            self.stats["stats_poll_fail"] += 1
            LOG.warning("firmware stats poll failed: %s", exc)
            return
        for key in ("adv_tx", "ap_running"):
            if key in fw:
                self.stats[key] = fw[key]

    def _adv_refresh_loop(self) -> None:
        # The firmware repeats the identical frame every 100 ms,
        # including its 802.11 sequence number. The reference LDN
        # implementation increments the sequence number on every
        # advertisement it sends; a receiver doing duplicate
        # suppression could discard repeats of one sequence number
        # after the first. Rebuild/re-set the frame every 2 s so
        # the sequence number advances (content and nonce stay
        # the same, as in the reference).
        while not self._adv_stop.wait(2.0):
            if self._started:
                self._send_advertisement()

    def _stats_loop(self) -> None:
        while not self._stats_stop.wait(10.0):
            self._poll_firmware_stats()
            LOG.info("LDN stats: %s", self.stats_line())

    def _eth_frame(self, dst: bytes, eth_proto: int, body: bytes) -> bytes:
        return dst + self.ap_mac + struct.pack(">H", eth_proto) + body

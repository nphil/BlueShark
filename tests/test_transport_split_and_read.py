"""Split-characteristic writes, await_response_ms=0, notify failure cleanup, and GATT reads."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

HAVE_HA = all(
    importlib.util.find_spec(name) is not None
    for name in ("homeassistant", "bleak", "bleak_retry_connector")
)

if HAVE_HA:
    from bleak.exc import BleakError

    from custom_components.blueshark import transport as transport_module
    from custom_components.blueshark.coordinator import async_get_transport
    from custom_components.blueshark.transport import (
        RawRead,
        StepTimeoutError,
        UnsupportedOperationError,
    )

ADDRESS = "AA:BB:CC:DD:EE:FF"
WRITE_ONLY_CHAR = "00002004-bed0-0080-aa55-4265644a6574"
NOTIFY_CHAR = "00002000-bed0-0080-aa55-4265644a6574"
READ_CHAR = "00002002-bed0-0080-aa55-4265644a6574"


class _FakeSplitGatt:
    """Fake Bleak client exposing split write-only, notify, and read characteristics."""

    def __init__(self, *, hang_read: bool = False) -> None:
        self.is_connected = True
        self.disconnected = False
        self.hang_read = hang_read
        self.chars = {
            WRITE_ONLY_CHAR: SimpleNamespace(properties=["write"]),
            NOTIFY_CHAR: SimpleNamespace(properties=["read", "write", "notify"]),
            READ_CHAR: SimpleNamespace(properties=["read", "write"]),
        }
        self.services = SimpleNamespace(get_characteristic=lambda u: self.chars.get(u))
        self.notify_calls: list[str] = []
        self.writes: list[tuple[str, bytes, bool]] = []
        self.read_values: dict[str, bytes] = {READ_CHAR: b"MySSID\x00"}
        self.handlers: dict[str, object] = {}

    async def start_notify(self, characteristic: str, callback, **_kwargs) -> None:
        self.notify_calls.append(characteristic)
        char = self.chars.get(characteristic)
        if char is None or ("notify" not in char.properties and "indicate" not in char.properties):
            raise BleakError(f"Characteristic {characteristic} does not have notify or indicate property set.")
        self.handlers[characteristic] = callback

    async def write_gatt_char(self, characteristic: str, payload: bytes, response: bool = True) -> None:
        self.writes.append((characteristic, bytes(payload), response))
        if characteristic == WRITE_ONLY_CHAR and NOTIFY_CHAR in self.handlers:
            cb = self.handlers[NOTIFY_CHAR]
            asyncio.get_running_loop().call_soon(cb, 0, bytearray(b"\xaa\xbb"))

    async def read_gatt_char(self, characteristic: str) -> bytearray:
        if self.hang_read:
            await asyncio.sleep(3600)
        return bytearray(self.read_values[characteristic])

    async def disconnect(self) -> None:
        self.disconnected = True
        self.is_connected = False


@unittest.skipUnless(HAVE_HA, "needs homeassistant, bleak and bleak-retry-connector")
class SplitCharacteristicAndReadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        for started in (
            patch.object(transport_module, "STEP_TIMEOUT_S", 0.05),
            patch.object(
                transport_module.bluetooth,
                "async_ble_device_from_address",
                return_value=SimpleNamespace(address=ADDRESS, name="dev"),
            ),
            patch.object(transport_module, "async_call_later", return_value=MagicMock()),
        ):
            started.start()
            self.addCleanup(started.stop)
        self.hass = SimpleNamespace(data={})

    async def test_await_zero_skips_subscribe_on_write_only_char(self) -> None:
        gatt = _FakeSplitGatt()
        transport = async_get_transport(self.hass, ADDRESS, "BedJet")

        async def _establish(*_a, **_k):
            return gatt

        with patch.object(transport_module, "establish_connection", side_effect=_establish):
            res = await transport.request(WRITE_ONLY_CHAR, b"\x01\x42", 0)

        self.assertEqual(gatt.notify_calls, [])
        self.assertEqual(gatt.writes, [(WRITE_ONLY_CHAR, b"\x01\x42", True)])
        self.assertEqual(res.sent, b"\x01\x42")
        self.assertIsNone(res.response)

    async def test_split_notify_characteristic_receives_reply(self) -> None:
        gatt = _FakeSplitGatt()
        transport = async_get_transport(self.hass, ADDRESS, "BedJet")

        async def _establish(*_a, **_k):
            return gatt

        with patch.object(transport_module, "establish_connection", side_effect=_establish):
            res = await transport.request(
                WRITE_ONLY_CHAR,
                b"\x01\x42",
                200,
                notify_characteristic=NOTIFY_CHAR,
                write_with_response=False,
            )

        self.assertEqual(gatt.notify_calls, [NOTIFY_CHAR])
        self.assertEqual(gatt.writes, [(WRITE_ONLY_CHAR, b"\x01\x42", False)])
        self.assertEqual(res.response, b"\xaa\xbb")

    async def test_failed_subscribe_cleans_notify_map_and_maps_error(self) -> None:
        gatt = _FakeSplitGatt()
        transport = async_get_transport(self.hass, ADDRESS, "BedJet")

        async def _establish(*_a, **_k):
            return gatt

        with patch.object(transport_module, "establish_connection", side_effect=_establish):
            with self.assertRaises(UnsupportedOperationError):
                await transport.request(WRITE_ONLY_CHAR, b"\x01\x42", 200)
            self.assertNotIn(WRITE_ONLY_CHAR, transport._notify)

            # Subsequent fire-and-forget write still succeeds cleanly on the same connection.
            res = await transport.request(WRITE_ONLY_CHAR, b"\x01\x42", 0)

        self.assertEqual(res.sent, b"\x01\x42")
        self.assertEqual(gatt.writes, [(WRITE_ONLY_CHAR, b"\x01\x42", True)])

    async def test_read_characteristic_returns_raw_read_and_validates_props(self) -> None:
        gatt = _FakeSplitGatt()
        transport = async_get_transport(self.hass, ADDRESS, "BedJet")

        async def _establish(*_a, **_k):
            return gatt

        with patch.object(transport_module, "establish_connection", side_effect=_establish):
            raw = await transport.read(READ_CHAR)
            self.assertIsInstance(raw, RawRead)
            self.assertEqual(raw.value, b"MySSID\x00")
            with self.assertRaises(UnsupportedOperationError):
                await transport.read(WRITE_ONLY_CHAR)
            with self.assertRaises(UnsupportedOperationError):
                await transport.read("00009999-0000-1000-8000-00805f9b34fb")

    async def test_hanging_read_drops_link_and_raises_step_timeout(self) -> None:
        gatt = _FakeSplitGatt(hang_read=True)
        transport = async_get_transport(self.hass, ADDRESS, "BedJet")

        async def _establish(*_a, **_k):
            return gatt

        with patch.object(transport_module, "establish_connection", side_effect=_establish):
            with self.assertRaises(StepTimeoutError):
                await transport.read(READ_CHAR)

        self.assertTrue(gatt.disconnected)
        self.assertFalse(transport.connected)
        self.assertFalse(transport.is_busy())


if __name__ == "__main__":
    unittest.main()

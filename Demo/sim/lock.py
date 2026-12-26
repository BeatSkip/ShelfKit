"""A simulated tag's lock: the key exchange of common/shelfkey/tagkey.c, without its 10 s of thinking."""

from __future__ import annotations

import os

from shelfkit import tagcrypto as tc, tagkeys

FREE, PUBLIC, WAIT, LOCKED = tagkeys.FREE, tagkeys.PUBLIC, tagkeys.WAIT, tagkeys.LOCKED
IMG_BEGIN, IMG_CHUNK, IMG_END, ZCHUNK, ZEND = 1, 2, 3, 11, 12
FW_BEGIN, FW_CHUNK, FW_END, WIPE, FW_BEGIN24, FW_CHUNK24 = 4, 5, 6, 8, 21, 22


class Lock:
    def __init__(self) -> None:
        self.nonce, self.counter = None, 0
        self.forget()

    def forget(self) -> None:
        self.state, self.key = FREE, None
        self.public, self.salt = bytes(32), bytes(16)
        self.code = None                    # the four digits, while they are to be compared
        self._secret, self._commit, self._parts, self._show = b"", b"", {}, False
        self._img, self._file, self._fw = b"", b"", bytearray()

    def save(self) -> dict:
        """What is in the tag's flash. A binding under way starts over, as after a reset."""
        if self.state != LOCKED:
            return {}
        return {"key": self.key.hex(), "public": self.public.hex(), "salt": self.salt.hex()}

    def load(self, saved: dict) -> None:
        self.forget()
        if saved:
            self.state = LOCKED
            self.key, self.public, self.salt = (bytes.fromhex(saved[k]) for k in ("key", "public", "salt"))

    @property
    def busy(self) -> bool:
        return self.state in (PUBLIC, WAIT)

    def info(self, length: int) -> bytes:
        """The answer to "are you locked?". Each has a new nonce."""
        self.nonce, self.counter = os.urandom(8), 0
        proof = tc.tag_mac(self.key, tc.D_INFO, self.nonce + bytes([self.state])) if self.key else bytes(8)
        return (bytes([1, self.state]) + self.nonce + proof + bytes(8) + self.public + self.salt)[:length]

    def open(self, m: bytes) -> bytes | None:
        """What the tag may carry out of this message; None = nothing."""
        op = m[0]
        if op == tagkeys.OP_BIND:
            if self.state != LOCKED:
                self._bind(m)
            return None
        if op == tagkeys.OP_SEAL:
            count, inner = int.from_bytes(m[1:3], "little"), m[3:-8]
            if not (self.key and self.nonce and count > self.counter and m[-8:] == tc.tag_mac(
                    self.key, tc.D_SEAL, self.nonce + m[1:3] + bytes([len(inner)]) + inner)):
                return None
            self.counter = count
            if inner[0] == tagkeys.OP_BIND:
                if inner[1] == 3 and self.state == WAIT:
                    self.state, self.code = LOCKED, None
                elif inner[1] == 4 and self.state == LOCKED:
                    self.forget()
                return None
            return inner if self.state == LOCKED and self._whole(inner) else None
        if self.state != LOCKED:
            return m
        if op in tagkeys.SEALED:
            return None
        self._collect(m)
        return m

    def _collect(self, m: bytes) -> None:
        """What the END's MAC has to cover."""
        op = m[0]
        if op == IMG_BEGIN:
            self._img, self._file = (bytes([len(m)]) + m if len(m) > 1 else b""), b""
        elif op == IMG_CHUNK:
            self._img += bytes([len(m)]) + m
        elif op == ZCHUNK:
            self._file += m[4:]
        elif op == ZEND:
            self._img, self._file = self._img + bytes([len(m)]) + m + self._file, b""
        elif op in (FW_BEGIN, FW_BEGIN24):
            self._fw = bytearray()
        elif op in (FW_CHUNK, FW_CHUNK24):
            self._fw += m[3 if op == FW_CHUNK else 4:]

    def _whole(self, m: bytes) -> bool:
        if m[0] == IMG_END:
            return m[1:] == tc.tag_mac(self.key, tc.D_IMAGE, self._img)
        if m[0] == FW_END:
            return m[1:] == tc.tag_mac(self.key, tc.D_FW, len(self._fw).to_bytes(4, "little") + bytes(self._fw))
        return True

    def _bind(self, m: bytes) -> None:
        step = m[1]
        if step == 1:
            self.forget()
            self._show, self._commit, self._secret = bool(m[2] & 1), m[3:19], os.urandom(32)
            self.public, self.state = tc.x25519(self._secret), PUBLIC
        elif step == 2 and self.state == PUBLIC:
            self._parts[m[2]] = m[3:19]
            if len(self._parts) < 3:
                return
            theirs, salt = self._parts[0] + self._parts[1], self._parts[2]
            if tc.digest(tc.H_COMMIT, theirs + salt) != self._commit:
                self.forget()
                return
            public = self.public + theirs + salt
            self.key = tc.digest(tc.H_KEY, tc.x25519(self._secret, theirs) + public)
            self.salt, self.state = salt, WAIT
            if self._show:
                self.code = [b % 10 for b in tc.digest(tc.H_CODE, public)[:4]]
        elif step == 0:
            self.forget()

"""Peer checks for the sockets only atlas-ui may use (``voice.sock``, ``market.sock``; contracts/services.md §2).

The peer is identified by the kernel (``SO_PEERCRED`` / ``LOCAL_PEERCRED``), never by anything it sends.
"""

from __future__ import annotations

import os
from typing import Final, Protocol

from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory, PeerCredentialError, SockLike

UI_PEER: Final = "atlas-ui"


class PeerAuthenticator(Protocol):
    def identify(self, sock: SockLike) -> str:
        """The service name of the connecting process, or raise ``PeerCredentialError``."""
        ...


class KernelPeer:
    """Production: the kernel-reported uid must belong to the ``atlas-ui`` Unix user."""

    def __init__(self) -> None:
        self._creds = KernelPeerCredentials()
        self._users = PasswdDirectory()

    def identify(self, sock: SockLike) -> str:
        name = self._users.user_name(self._creds.peer_uid(sock))
        if name != UI_PEER:
            raise PeerCredentialError("peer is not atlas-ui")
        return name


class SameUserPeer:
    """DEVELOPMENT FALLBACK (a Mac has no ``atlas-ui`` user): the peer must run as this process's uid, and the
    socket lives in a 0700 directory. Same reasoning as ``atlas.core.control.SameUserPeers``. Never on the Pi."""

    def __init__(self) -> None:
        self._creds = KernelPeerCredentials()

    def identify(self, sock: SockLike) -> str:
        if self._creds.peer_uid(sock) != os.getuid():
            raise PeerCredentialError("peer uid differs (dev fallback)")
        return UI_PEER

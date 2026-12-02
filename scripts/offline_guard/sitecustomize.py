"""Test-process guard, inherited by CLI subprocesses through PYTHONPATH."""

import ipaddress
import socket


def loopback(host):
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except (ValueError, AttributeError):
        return False


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_getaddrinfo = socket.getaddrinfo
_sendto = socket.socket.sendto


def checked_address(sock, address):
    if sock.family in (socket.AF_INET, socket.AF_INET6) and not loopback(address[0]):
        raise AssertionError("Offline suite blocked non-loopback network access")


def connect(sock, address):
    checked_address(sock, address)
    return _connect(sock, address)


def connect_ex(sock, address):
    checked_address(sock, address)
    return _connect_ex(sock, address)


def getaddrinfo(host, *args, **kwargs):
    if host is not None and not loopback(host):
        raise AssertionError("Offline suite blocked external DNS")
    return _getaddrinfo(host, *args, **kwargs)


def sendto(sock, data, *args):
    checked_address(sock, args[-1])
    return _sendto(sock, data, *args)


socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
socket.socket.sendto = sendto
socket.getaddrinfo = getaddrinfo

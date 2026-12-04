#!/usr/bin/env python3
"""Доверие корневому сертификату Минцифры — только для перечисленных узлов.

iss.moex.com и www.moex.com отдают цепочку «Russian Trusted Sub CA → Russian Trusted Root CA»; в образе
python:3.12-alpine этого корня нет, запрос падает с CERTIFICATE_VERIFY_FAILED. Корень добавляется
к штатным, а не заменяет их, и применяется только к узлам из HOSTS: остальные запросы идут со
штатным набором. Проверка сертификата нигде не отключается.

Корень действует до 27.02.2032. Отпечаток SHA-256 — ROOT_SHA256; сверить можно с опубликованным
на gosuslugi.ru/crt. Только stdlib.
"""
import contextlib
import os
import ssl
import tempfile
import threading
from pathlib import Path
import urllib.parse
import urllib.request

HOSTS = frozenset({"iss.moex.com", "www.moex.com"})   # www — страница выпуска (кредитные рейтинги, monitor_ratings)
ROOT_SHA256 = "D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31"
ROOT_PEM = """\
-----BEGIN CERTIFICATE-----
MIIFwjCCA6qgAwIBAgICEAAwDQYJKoZIhvcNAQELBQAwcDELMAkGA1UEBhMCUlUx
PzA9BgNVBAoMNlRoZSBNaW5pc3RyeSBvZiBEaWdpdGFsIERldmVsb3BtZW50IGFu
ZCBDb21tdW5pY2F0aW9uczEgMB4GA1UEAwwXUnVzc2lhbiBUcnVzdGVkIFJvb3Qg
Q0EwHhcNMjIwMzAxMjEwNDE1WhcNMzIwMjI3MjEwNDE1WjBwMQswCQYDVQQGEwJS
VTE/MD0GA1UECgw2VGhlIE1pbmlzdHJ5IG9mIERpZ2l0YWwgRGV2ZWxvcG1lbnQg
YW5kIENvbW11bmljYXRpb25zMSAwHgYDVQQDDBdSdXNzaWFuIFRydXN0ZWQgUm9v
dCBDQTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMfFOZ8pUAL3+r2n
qqE0Zp52selXsKGFYoG0GM5bwz1bSFtCt+AZQMhkWQheI3poZAToYJu69pHLKS6Q
XBiwBC1cvzYmUYKMYZC7jE5YhEU2bSL0mX7NaMxMDmH2/NwuOVRj8OImVa5s1F4U
zn4Kv3PFlDBjjSjXKVY9kmjUBsXQrIHeaqmUIsPIlNWUnimXS0I0abExqkbdrXbX
YwCOXhOO2pDUx3ckmJlCMUGacUTnylyQW2VsJIyIGA8V0xzdaeUXg0VZ6ZmNUr5Y
Ber/EAOLPb8NYpsAhJe2mXjMB/J9HNsoFMBFJ0lLOT/+dQvjbdRZoOT8eqJpWnVD
U+QL/qEZnz57N88OWM3rabJkRNdU/Z7x5SFIM9FrqtN8xewsiBWBI0K6XFuOBOTD
4V08o4TzJ8+Ccq5XlCUW2L48pZNCYuBDfBh7FxkB7qDgGDiaftEkZZfApRg2E+M9
G8wkNKTPLDc4wH0FDTijhgxR3Y4PiS1HL2Zhw7bD3CbslmEGgfnnZojNkJtcLeBH
BLa52/dSwNU4WWLubaYSiAmA9IUMX1/RpfpxOxd4Ykmhz97oFbUaDJFipIggx5sX
ePAlkTdWnv+RWBxlJwMQ25oEHmRguNYf4Zr/Rxr9cS93Y+mdXIZaBEE0KS2iLRqa
OiWBki9IMQU4phqPOBAaG7A+eP8PAgMBAAGjZjBkMB0GA1UdDgQWBBTh0YHlzlpf
BKrS6badZrHF+qwshzAfBgNVHSMEGDAWgBTh0YHlzlpfBKrS6badZrHF+qwshzAS
BgNVHRMBAf8ECDAGAQH/AgEEMA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsF
AAOCAgEAALIY1wkilt/urfEVM5vKzr6utOeDWCUczmWX/RX4ljpRdgF+5fAIS4vH
tmXkqpSCOVeWUrJV9QvZn6L227ZwuE15cWi8DCDal3Ue90WgAJJZMfTshN4OI8cq
W9E4EG9wglbEtMnObHlms8F3CHmrw3k6KmUkWGoa+/ENmcVl68u/cMRl1JbW2bM+
/3A+SAg2c6iPDlehczKx2oa95QW0SkPPWGuNA/CE8CpyANIhu9XFrj3RQ3EqeRcS
AQQod1RNuHpfETLU/A2gMmvn/w/sx7TB3W5BPs6rprOA37tutPq9u6FTZOcG1Oqj
C/B7yTqgI7rbyvox7DEXoX7rIiEqyNNUguTk/u3SZ4VXE2kmxdmSh3TQvybfbnXV
4JbCZVaqiZraqc7oZMnRoWrXRG3ztbnbes/9qhRGI7PqXqeKJBztxRTEVj8ONs1d
WN5szTwaPIvhkhO3CO5ErU2rVdUr89wKpNXbBODFKRtgxUT70YpmJ46VVaqdAhOZ
D9EUUn4YaeLaS8AjSF/h7UkjOibNc4qVDiPP+rkehFWM66PVnP1Msh93tc+taIfC
EYVMxjh8zNbFuoc7fzvvrFILLe7ifvEIUqSVIC/AzplM/Jxw7buXFeGP1qVCBEHq
391d/9RAfaZ12zkwFsl+IKwE/OZxW8AHa9i1p4GO0YSNuczzEm4=
-----END CERTIFICATE-----
"""

_ctx = None


def trusted(url):
    """Нужен ли узлу адреса дополнительный корень."""
    return (urllib.parse.urlsplit(url).hostname or "").lower() in HOSTS


def context():
    """Штатные корни + корень Минцифры (один объект на процесс)."""
    global _ctx
    if _ctx is None:
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cadata=ROOT_PEM)
        _ctx = ctx
    return _ctx


def urlopen(rq, timeout):
    """urllib.request.urlopen; дополнительный корень — только для узлов из HOSTS."""
    url = rq.full_url if isinstance(rq, urllib.request.Request) else rq
    if trusted(url):
        return urllib.request.urlopen(rq, timeout=timeout, context=context())
    return urllib.request.urlopen(rq, timeout=timeout)


# ───── скрипты скиллов, которые сайт запускает сам (макросрез, сборка снапшота, капитал, стресс) ─────
# Они ходят на iss.moex.com обычным urllib и про этот модуль не знают: без этого автосрез макро остаётся без курсов и
# нефти (CERTIFICATE_VERIFY_FAILED). Им передаётся файл «штатные корни + корень Минцифры» через переменную SSL_CERT_FILE:
# дочернему процессу — в его окружении (child_env), скрипту в самом процессе — на время его работы (process_trust).
# В остальное время и для остальных запросов hub-notify (модель, push, ленты) набор корней штатный.
BUNDLE_NAME = "ca-bundle-ru.pem"
_CA_CANDIDATES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/opt/homebrew/etc/openssl@3/cert.pem",
                  "/usr/local/etc/openssl@3/cert.pem")
_env_lock = threading.Lock()


def _system_ca_text():
    """Текст штатного набора корней (PEM) или None: без него файл не собирается — корень Минцифры один штатных не заменяет."""
    paths = ssl.get_default_verify_paths()
    for cand in (os.environ.get("RU_TRUST_BASE_CA"), paths.cafile, paths.openssl_cafile, *_CA_CANDIDATES):
        try:
            if cand and os.path.isfile(cand):
                text = Path(cand).read_text(encoding="ascii", errors="ignore")
                if "BEGIN CERTIFICATE" in text:
                    return text
        except OSError:
            continue
    return None


def bundle_file(data_dir=None):
    """Путь файла «штатные корни + корень Минцифры» (создаётся и обновляется по содержимому) или None."""
    base = _system_ca_text()
    if base is None:
        return None
    text = base.rstrip("\n") + "\n" + ROOT_PEM.strip() + "\n"
    for d in (data_dir, os.environ.get("NOTIFY_DATA"), "/data", tempfile.gettempdir()):
        if not d:
            continue
        try:
            path = Path(d) / "certs" / BUNDLE_NAME
            if not (path.is_file() and path.read_text(encoding="ascii", errors="ignore") == text):
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="ascii")
                os.replace(tmp, path)
            return str(path)
        except OSError:
            continue
    return None


def child_env(env=None, data_dir=None):
    """Окружение дочернего процесса со скриптом скилла: SSL_CERT_FILE = файл с корнем Минцифры (нет файла — как было)."""
    out = dict(os.environ if env is None else env)
    path = bundle_file(data_dir)
    if path:
        out["SSL_CERT_FILE"] = path
    return out


@contextlib.contextmanager
def process_trust(data_dir=None):
    """На время блока запросы ЭТОГО процесса со штатным контекстом доверяют и корню Минцифры (для скрипта скилла,
    исполняемого внутри hub-notify). Один блок за раз; после выхода окружение прежнее."""
    path = bundle_file(data_dir)
    if not path:
        yield None
        return
    with _env_lock:
        old = os.environ.get("SSL_CERT_FILE")
        old_opener = urllib.request._opener
        os.environ["SSL_CERT_FILE"] = path
        # urllib держит общий открыватель с контекстом, собранным при первом запросе процесса: одной переменной мало —
        # на время блока ставится открыватель с контекстом «штатные корни + корень Минцифры»
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=context())))
        try:
            yield path
        finally:
            urllib.request._opener = old_opener
            if old is None:
                os.environ.pop("SSL_CERT_FILE", None)
            else:
                os.environ["SSL_CERT_FILE"] = old

#!/usr/bin/env python3
"""Подготовить из профиля VPNUS конфигурацию Xray с локальным SOCKS."""

import argparse
from http.client import HTTPException
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import secrets
import tarfile
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPCookieProcessor, HTTPRedirectHandler, Request


MAX_RESPONSE = 8 * 1024 * 1024
PROFILE_SECTIONS = ("routing", "dns", "observatory", "burstObservatory", "policy", "stats", "fakedns")
LOCAL_PROTOCOLS = {"freedom", "blackhole", "dns", "loopback"}


class ProfileError(ValueError):
    """Ошибка, которую можно показать без раскрытия параметров профиля."""


def read_limited(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ProfileError("Размер входных данных превышает допустимый.")
    return data


def write_private(path, data):
    # Публикуем готовый файл атомарно. Уже существующий файл сохраняет своё содержимое.
    with NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        os.link(temp.name, path)


def https_origin(url):
    if re.search(r"[\x00-\x20\x7f]", url):
        raise ProfileError("Нужен корректный HTTPS-адрес подписки.")
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and parts.username is None and not parts.fragment:
            port = 443 if parts.port is None else parts.port
            if port > 0:
                return parts.hostname, port
    except ValueError:
        pass
    raise ProfileError("Нужен корректный HTTPS-адрес подписки.")


class SameOriginRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if https_origin(req.full_url) != https_origin(newurl):
            raise ProfileError("Подписка перенаправляет запрос на другой узел. Используй сохранённый JSON.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def package_member(archive, name):
    # getmember возвращает последнюю запись, если имя встречается несколько раз.
    try:
        member = archive.getmember(name)
    except KeyError:
        raise ProfileError(f"В архиве отсутствует {name}.") from None
    if not member.isfile() or not 1 <= member.size <= 4096:
        raise ProfileError(f"Некорректная запись {name} в архиве.")
    with archive.extractfile(member) as stream:
        return read_limited(stream, 4096).decode("ascii").strip()


def subscription_info(path):
    with tarfile.open(path, "r:gz") as archive:
        arch = package_member(archive, "etc/vpnus/arch")
        version = package_member(archive, "etc/vpnus/version")
        url = package_member(archive, "etc/vpnus/sub.url")
    if arch != "aarch64":
        raise ProfileError("Для KN-1012 нужен архив VPNUS aarch64.")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ProfileError("Некорректная версия пакета VPNUS.")
    https_origin(url)
    return url, version


def device_id(path):
    try:
        with path.open("rb") as stream:
            value = read_limited(stream, 64).strip()
    except FileNotFoundError:
        value = secrets.token_hex(16).encode("ascii")
        try:
            write_private(path, value + b"\n")
        except FileExistsError:
            with path.open("rb") as stream:
                value = read_limited(stream, 64).strip()
    if not re.fullmatch(rb"[0-9a-f]{32}", value):
        raise ProfileError("Файл идентификатора должен содержать 32 строчные шестнадцатеричные цифры.")
    return "router-" + value.decode("ascii")


def download_profile(archive_path, id_path):
    url, version = subscription_info(archive_path)
    request = Request(url, headers={
        "User-Agent": f"VPSUS-ROUTER/{version}",
        "x-hwid": device_id(id_path),
        "x-vpnus-router": "1",
    })
    opener = build_opener(SameOriginRedirect(), HTTPCookieProcessor(CookieJar()))
    with opener.open(request, timeout=30) as reply:
        return read_limited(reply, MAX_RESPONSE)


def select_profile(data, index):
    try:
        result = json.loads(data)
    except (ValueError, RecursionError):
        raise ProfileError("Ожидался JSON-ответ VPNUS или полный JSON-профиль Xray.") from None
    profiles = result if isinstance(result, list) else [result]
    if not 0 <= index < len(profiles) or not isinstance(profiles[index], dict):
        raise ProfileError("По указанному индексу нет JSON-профиля Xray.")
    return profiles[index]


def prepare_profile(profile, port):
    inbounds = profile.get("inbounds")
    outbounds = profile.get("outbounds")
    if not isinstance(inbounds, list) or not isinstance(outbounds, list):
        raise ProfileError("В профиле нужны массивы inbounds и outbounds.")
    if any(profile.get(key) for key in ("api", "metrics", "reverse", "services")):
        raise ProfileError("В профиле есть дополнительные службы Xray.")
    socks = [entry for entry in inbounds if isinstance(entry, dict) and entry.get("tag") == "socks"]
    if len(socks) != 1 or socks[0].get("protocol") != "socks":
        raise ProfileError("Нужен ровно один SOCKS-вход с тегом socks.")
    settings = socks[0].get("settings", {})
    if not isinstance(settings, dict):
        raise ProfileError("Некорректные настройки SOCKS.")

    has_proxy = False
    for index, outbound in enumerate(outbounds):
        if not isinstance(outbound, dict):
            raise ProfileError(f"Некорректный outbound[{index}].")
        protocol = outbound.get("protocol")
        if isinstance(protocol, str) and protocol in LOCAL_PROTOCOLS:
            continue
        stream = outbound.get("streamSettings")
        if protocol != "vless" or not isinstance(stream, dict) or stream.get("security") != "reality":
            raise ProfileError(f"Для outbound[{index}] требуется VLESS с REALITY.")
        transports = (stream.get("network", "tcp"), stream.get("method", "tcp"))
        if any(transport not in ("tcp", "raw") for transport in transports):
            raise ProfileError(f"Для outbound[{index}] требуется транспорт TCP/RAW.")
        has_proxy = True
    if not has_proxy:
        raise ProfileError("В профиле отсутствует VLESS TCP/REALITY.")

    local_socks = {
        "tag": "socks",
        "protocol": "socks",
        "listen": "127.0.0.1",
        "port": port,
        "settings": {**settings, "udp": True},
    }
    if "sniffing" in socks[0]:
        local_socks["sniffing"] = socks[0]["sniffing"]
    config = {section: profile[section] for section in PROFILE_SECTIONS if section in profile}
    config.update(log={"loglevel": "warning"}, inbounds=[local_socks], outbounds=outbounds)
    return config


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--response", type=Path, help="Сохранённый JSON-ответ VPNUS или профиль Xray.")
    source.add_argument("--fetch-from", type=Path, help="Получить JSON по подписке из архива VPNUS.")
    parser.add_argument("--device-id-file", type=Path, help="Постоянный приватный файл для --fetch-from.")
    parser.add_argument("--index", type=int, default=0, help="Индекс профиля в массиве, начиная с нуля.")
    parser.add_argument("--port", type=int, default=10808, help="Порт SOCKS на 127.0.0.1.")
    parser.add_argument("--output", type=Path, required=True, help="Путь к новому JSON-файлу.")
    args = parser.parse_args()
    if bool(args.fetch_from) != bool(args.device_id_file):
        parser.error("--fetch-from и --device-id-file используются вместе.")
    if args.index < 0 or not 1 <= args.port <= 65535:
        parser.error("Нужен неотрицательный индекс и порт от 1 до 65535.")
    if os.path.lexists(args.output):
        parser.error("Выходной файл уже существует. Выбери новый путь.")
    if args.device_id_file and args.output.resolve() == args.device_id_file.resolve():
        parser.error("Пути к профилю и к идентификатору должны различаться.")
    return parser, args


def main():
    parser, args = parse_args()
    try:
        if args.response:
            with args.response.open("rb") as stream:
                data = read_limited(stream, MAX_RESPONSE)
        else:
            data = download_profile(args.fetch_from, args.device_id_file)
        config = prepare_profile(select_profile(data, args.index), args.port)
        write_private(args.output, (json.dumps(config, indent=2, allow_nan=False) + "\n").encode())
    except HTTPError as exc:
        parser.error(f"Сервер подписки вернул HTTP {exc.code}.")
    except (URLError, HTTPException):
        parser.error("Не удалось получить ответ от сервера подписки.")
    except (UnicodeError, RecursionError, tarfile.TarError):
        parser.error("Не удалось прочитать данные в ожидаемом формате.")
    except FileExistsError:
        parser.error("Выходной файл уже существует. Выбери новый путь.")
    except OSError:
        parser.error("Ошибка чтения или записи локального файла либо соединения.")
    except ProfileError as exc:
        parser.error(str(exc))
    except ValueError:
        parser.error("Некорректные входные данные.")
    print(f"Профиль Xray сохранён с правами 0600. SOCKS 127.0.0.1:{args.port}.")


if __name__ == "__main__":
    main()

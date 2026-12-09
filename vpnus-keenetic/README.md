# VPNUS на Keenetic Giga KN-1012

Entware установлен во внутреннюю память Giga KN-1012. Xray подключается к VPNUS по VLESS TCP/REALITY. XKeen в режиме Hybrid направляет трафик выбранного сегмента в Xray. После проверки одного устройства к политике `xkeen` назначили сегмент 3-го этажа.

```mermaid
flowchart LR
    LAN["Устройства 3-го этажа"] --> Policy["Политика xkeen"]
    Policy --> XKeen["XKeen Hybrid"]
    XKeen --> Xray["Xray в Entware"]
    Xray --> VPNUS["VPNUS · VLESS TCP/REALITY"]
    VPNUS --> Internet["Интернет"]
    Xray -->|"Домены из правила direct"| Internet
```

## 1. Подготовка Entware

Архивы VPNUS №2 для Ultra NC-1812 и №3 для Hopper KN-3811 совпали побайтово. Для Giga KN-1012 подходит архитектура `aarch64`. За основу взяли архив №3. Его установочные скрипты рассчитаны на OpenWrt. Xray установили из Entware, а параметры подключения получили из подписки в архиве. [Документация Entware для Giga](https://support.netcraze.ru/giga/nc-1012/ru/18482-installing-opkg-entware-in-the-router-s-internal-memory.html)

В консоли Entware проверили архитектуру и место на внутреннем накопителе, затем установили Xray и curl.

```sh
uname -m
opkg print-architecture
df -h /opt
opkg update
opkg install xray-core curl
/opt/sbin/xray version
```

Ниже команды для проверенного подключения с Мака к `root@192.168.1.1` по SSH на порту `222`.

## 2. Подготовка профиля VPNUS

Из каталога `vpnus-keenetic` создай приватную папку вне репозитория.

```sh
private_dir="$HOME/.vpnus-keenetic"
mkdir -m 700 -p "$private_dir"
```

Для сохранённого массива профилей VPNUS используй локальный JSON-файл.

```sh
python3 prepare_profile.py \
  --response "$private_dir/response.json" \
  --index 20 \
  --output "$private_dir/vpnus-socks.json"
```

В полученном массиве подошёл профиль с индексом `20`. Индексация начинается с нуля. При обновлении подписки порядок профилей может измениться. Для полного конфига Xray с одним профилем и входом `socks` используй индекс `0`.

Из архива №3 мы получили подписку в режиме `--fetch-from`.

```sh
python3 prepare_profile.py \
  --fetch-from "$HOME/Downloads/Telegram Desktop/vpnus-router (3).tar.gz" \
  --device-id-file "$private_dir/device-id" \
  --index 20 \
  --output "$private_dir/vpnus-socks.json"
```

Запрос использует последнюю запись `etc/vpnus/sub.url` из архива и заголовки штатного клиента VPNUS. Сохрани файл `device-id` для повторных запросов. При перенаправлении на другой узел используй локальный JSON. Для повторного запуска с существующим `vpnus-socks.json` укажи новый путь в `--output`.

Скрипт проверяет, что каждый прокси-выход использует VLESS TCP/RAW с REALITY. Он сохраняет выходы, правила и балансировщики провайдера, включая настроенные прямые маршруты. Для проверки оставляет один SOCKS-вход на `127.0.0.1:10808` с UDP. Если этот порт занят, выбери другой через `--port`.

## 3. Проверка SOCKS на роутере

Загрузи профиль с Мака в `/opt/etc/vpnus/vpnus-socks.json` с правами `0600`.

```sh
ssh -p 222 root@192.168.1.1 '
  umask 077
  mkdir -p /opt/etc/vpnus &&
  set -C &&
  cat > /opt/etc/vpnus/vpnus-socks.json
' < "$HOME/.vpnus-keenetic/vpnus-socks.json"
```

В первом окне Terminal проверь конфигурацию и запусти Xray в переднем плане. [Команды Xray](https://xtls.github.io/en/document/command)

```sh
ssh -t -p 222 root@192.168.1.1 '
  /opt/sbin/xray run -test -config /opt/etc/vpnus/vpnus-socks.json &&
  exec /opt/sbin/xray run -config /opt/etc/vpnus/vpnus-socks.json
'
```

Во втором окне сравни внешний IP обычного запроса и запроса через SOCKS на роутере.

```sh
ssh -p 222 root@192.168.1.1 '
  /opt/bin/curl -fsS --max-time 20 --noproxy "*" -w "\n" https://api.ipify.org
  /opt/bin/curl -fsS --max-time 20 --noproxy "" -w "\n" \
    --socks5-hostname 127.0.0.1:10808 https://api.ipify.org
'
```

Пробный HTTPS-запрос через SOCKS вернул `HTTP/2 200`. В журнале Xray он прошёл по маршруту `socks >> proxy`.

## 4. Политика доступа Keenetic

1. В **«Настройки системы → Изменить набор компонентов»** включи **«Модули ядра подсистемы Netfilter»**.
2. В **«Интернет → Приоритеты подключений → Политики доступа в интернет»** создай политику `xkeen` и отметь **«Подключение Ethernet»**.
3. Во вкладке **«Применение политик»** назначь `xkeen` одному тестовому устройству. Mac, с которого открыт SSH, оставь в его текущей политике.

Выбор устройств и сегментов происходит в KeeneticOS. XKeen использует эту политику для перехвата их трафика. [Политики доступа Keenetic](https://support.netcraze.ru/giga/nc-1012/ru/26776-internet-access-for-specific-devices-via-different-connections.html) · [Политики XKeen](https://github.com/jameszeroX/XKeen/wiki/Configuration#пользовательские-политики)

## 5. Переход с пробного Xray на XKeen

На Mac сохранили приватный архив `~/.vpnus-keenetic/vpnus-xkeen-configs.tar.gz`. Он содержит пять файлов JSON. В `03_inbounds.json` взяли штатные входы `redirect` для TCP и `tproxy` для UDP из XKeen 2.1, добавили прежний локальный SOCKS. Логирование, DNS, исходящие подключения и правила сохранили из рабочего профиля VPNUS. [Режим Hybrid](https://github.com/jameszeroX/XKeen/wiki/XKeen-modes)

Загрузи файлы во временную папку и проверь их, пока пробный Xray ещё работает.

```sh
ssh -p 222 root@192.168.1.1 '
  set -e
  umask 077
  mkdir -p /opt/etc/xray
  mkdir /opt/etc/xray/vpnus-stage
  tar -xzf - -C /opt/etc/xray/vpnus-stage
  /opt/sbin/xray run -test -confdir /opt/etc/xray/vpnus-stage
  /opt/bin/curl -fsSL --max-time 60 -o /tmp/install-xkeen-vpnus.sh \
    https://raw.githubusercontent.com/jameszeroX/XKeen/main/install.sh
' < "$HOME/.vpnus-keenetic/vpnus-xkeen-configs.tar.gz"
```

После успешной проверки **останови пробный Xray через `Ctrl+C` в первом окне**, затем запусти установщик. В меню выбора ядра нажми `0`, чтобы использовать установленный Xray. Пропусти GeoSite, GeoIP и GeoIPSET. Автозапуск можно включить после проверки. [Установка XKeen](https://github.com/jameszeroX/XKeen/wiki/Порядок-установки)

```sh
ssh -t -p 222 root@192.168.1.1 'sh /tmp/install-xkeen-vpnus.sh --legacy 2.1'
```

Проверь, что XKeen прочитал политику. В выводе должна быть строка вида `xkeen=268434090`. Сам код назначает KeeneticOS.

```sh
ssh -p 222 root@192.168.1.1 '/opt/sbin/xkeen -pbr codes'
```

После проверки активируй подготовленные файлы. Прежняя папка конфигурации сохранится рядом с новой.

```sh
ssh -p 222 root@192.168.1.1 '
  set -e
  cd /opt/etc/xray
  /opt/sbin/xkeen -pbr codes | grep -Eq "^xkeen=[0-9]+$"
  /opt/sbin/xray run -test -confdir vpnus-stage
  if [ -d configs ]; then
    mv configs "configs.before-vpnus.$(date +%Y%m%d-%H%M%S)"
  fi
  mv vpnus-stage configs
  /opt/sbin/xkeen -start
  /opt/sbin/xkeen -status
'
```

## 6. Проверка и подключение сегмента

Мы открыли проверку IP на тестовом устройстве по Wi-Fi с выключенными мобильными данными. Внешний адрес изменился. Затем в **«Приоритеты подключений → Применение политик»** назначили `xkeen` всему сегменту 3-го этажа. Обычный выход можно проверить с устройства вне этого сегмента. [Проверка внешнего IP](https://api.ipify.org/)

Для автоматического запуска XKeen после перезагрузки используй `-auto on`. Для временной остановки и возврата к обычной маршрутизации используй `-stop`.

```sh
ssh -p 222 root@192.168.1.1 '/opt/sbin/xkeen -auto on'
```

```sh
ssh -p 222 root@192.168.1.1 '/opt/sbin/xkeen -stop'
```

## Где менять маршрутизацию

| Что нужно изменить | Где настроить |
| --- | --- |
| Какие устройства и сегменты попадают под проксирование | Веб-интерфейс Keenetic, **«Приоритеты подключений → Применение политик»** |
| Какие порты XKeen перехватывает и какие внешние IP или подсети исключает из перехвата | `/opt/etc/xkeen/port_proxying.lst`, `/opt/etc/xkeen/port_exclude.lst`, `/opt/etc/xkeen/ip_exclude.lst` |
| Какие домены и IP идут через VPNUS, напрямую или блокируются после перехвата | `/opt/etc/xray/configs/05_routing.json`, массив `routing.rules` |

В Xray правила применяются в порядке списка до первого совпадения. В текущем профиле `proxy` ведёт в VPNUS, `direct` выпускает трафик напрямую, `block` блокирует. Чтобы добавить домен в прямой маршрут, допиши `domain:example.org` в массив `domain` существующего правила с `"outboundTag": "direct"`. [Маршрутизация Xray](https://xtls.github.io/en/config/routing) · [Внешние списки XKeen](https://github.com/jameszeroX/XKeen/wiki/Configuration#внешние-списки-портов-и-ip)

После правки правил Xray проверь конфигурацию и перезапусти XKeen.

```sh
ssh -p 222 root@192.168.1.1 '
  /opt/sbin/xray run -test -confdir /opt/etc/xray/configs &&
  /opt/sbin/xkeen -restart
'
```

#!/usr/bin/env bash
# Install, update or remove the ShelfKit server on a Raspberry Pi or another Linux computer.
#
#   curl -fsSL https://raw.githubusercontent.com/BeatSkip/ShelfKit/main/install.sh | bash
#
# It asks a few questions, installs what is missing, downloads ShelfKit, and starts it as a
# service. Run it again to update or to change the answers. Without questions:
#
#   curl -fsSL .../install.sh | bash -s -- --yes --port 8080
#
# Options (--help lists them too):
#   --yes              ask nothing, use the defaults and the options given here
#   --address A        port:  http://name.local:8765, also for behind a reverse proxy (default)
#                      name:  http://name.local
#                      path:  http://name.local/shelfkit
#   --port N           port of the web page (8765; name and path use 80 when it is free)
#   --local-only       only this computer can open the page (default: the whole network)
#   --network          the whole network can open the page
#   --version V        latest (the newest release), main (newest code) or a tag such as v1.4.0
#   --dir PATH         folder to install in (~/ShelfKit)
#   --hub PORT         serial port of a hub, may be repeated; "auto" takes every USB serial port
#   --no-service       do not install a service; start it yourself with: shelfkit run
#   --update           update, with the settings it has
#   --uninstall        remove the service and the command; asks before deleting your data
#
# Packages are installed with apt (Raspberry Pi OS, Debian, Ubuntu). On another system it
# says what is missing. Everything is inside functions, and main runs on the last line, so a
# download that breaks off half-way does nothing.

set -euo pipefail

REPO_URL="${SHELFKIT_REPO_URL:-https://github.com/BeatSkip/ShelfKit}"
SCRIPT_URL="${SHELFKIT_SCRIPT_URL:-https://raw.githubusercontent.com/BeatSkip/ShelfKit/main/install.sh}"
CONF=/etc/shelfkit.conf
UNIT=/etc/systemd/system/shelfkit.service
COMMAND=/usr/local/bin/shelfkit
MARK=.git/shelfkit-installer          # in a folder this script made, and may update

PORT="" HOST="" ADDRESS="" VERSION="" DIR="" SERVICE="" RUN_USER=""
BASE=/shelfkit                         # the path of --address path
HUBS=() HUBS_GIVEN=0 PI_UART=0 PIN_RESET="" PIN_BOOT=""
PI_DEV=/dev/serial0 PI_JUNO=0 JUNO_DEV="" JUNO_OVERLAY=""
BOOT_CONFIG="${SHELFKIT_BOOT_CONFIG:-/boot/firmware/config.txt}"
YES=0 ACTION="" INSTALLED=0 PI_MODEL="" REBOOT=0 LOG="" TTY=0 OLD_PORT="" OLD_URL=""
NEW_ADDRESS=0 CODE_ONLY=0 PREV="" PREV_REF=""        # --code-only: the server's own update button; PREV = go back to

# ── talking ────────────────────────────────────────────────────────────────
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    B=$'\e[1m' D=$'\e[2m' R=$'\e[31m' G=$'\e[32m' Y=$'\e[33m' N=$'\e[0m'
else
    B="" D="" R="" G="" Y="" N=""
fi
say()  { printf '%s\n' "$*"; }
head_() { printf '\n%s%s%s\n' "$B" "$*" "$N"; }
ok()   { printf '  %s✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$*"; }
die()  { go_back; printf '\n%sError:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

# The script itself arrives on stdin (curl | bash), so answers are read from the terminal.
ask() {     # ask "question" "default" -> REPLY
    local hint=""
    [ -n "$2" ] && hint=" ${D}[$2]${N}"
    REPLY=""
    if [ "$YES" = 0 ]; then
        printf '%s%s: ' "$1" "$hint" > /dev/tty
        IFS= read -r REPLY < /dev/tty || die "stopped"
    fi
    [ -n "$REPLY" ] || REPLY="$2"
}
yes_no() {  # yes_no "question" y|n
    local d="y/N"
    [ "$2" = y ] && d="Y/n"
    while :; do
        ask "$1" "$d"
        case "$REPLY" in
            y|Y|yes|Yes|Y/n) return 0 ;;
            n|N|no|No|y/N) return 1 ;;
        esac
        say "  Please answer y or n."
    done
}
choose() {  # choose "question" default-number "option" ... -> REPLY = number
    local q="$1" d="$2" i=1 o
    shift 2
    say "$q"
    for o in "$@"; do say "  $i) $o"; i=$((i + 1)); done
    while :; do
        ask "Choice" "$d"
        [[ "$REPLY" =~ ^[0-9]+$ ]] && [ "$REPLY" -ge 1 ] && [ "$REPLY" -le $# ] && return 0
        say "  Please type a number from 1 to $#."
    done
}

# ── running things ─────────────────────────────────────────────────────────
as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }
as_user() {
    if [ "$(id -un)" = "$RUN_USER" ]; then "$@"
    else as_root runuser -u "$RUN_USER" -- env "HOME=$(home_of "$RUN_USER")" "$@"; fi
}
home_of() { getent passwd "$1" | cut -d: -f6; }
quietly() {  # quietly "what" command... : output to the log, shown only when it fails
    local what="$1"
    shift
    printf '  %s…%s %s' "$D" "$N" "$what"
    if "$@" >> "$LOG" 2>&1 < /dev/null; then
        printf '\r  %s✓%s %s\n' "$G" "$N" "$what"
    else
        printf '\r  %s✗%s %s\n' "$R" "$N" "$what"
        return 1
    fi
}
must() {
    quietly "$@" && return 0
    printf '\n%sThe last lines of %s:%s\n' "$D" "$LOG" "$N" >&2
    tail -n 15 "$LOG" >&2
    die "$1 failed. Nothing you had was deleted. Run the installer again to continue."
}
have() { command -v "$1" > /dev/null 2>&1; }
python_ok() { python3 -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 10))' > /dev/null 2>&1; }
port_busy() { (exec 3<> "/dev/tcp/127.0.0.1/$1") 2> /dev/null; }
web_server() {      # the web server that has port 80, when it is one we know how to set up
    local s
    has_systemd || return 0
    for s in nginx apache2 caddy lighttpd; do systemctl is-active --quiet "$s" && printf '%s' "$s" && return 0; done
    return 0
}
name_local() { printf '%s.local' "$(hostname | cut -d. -f1 | tr '[:upper:]' '[:lower:]')"; }
page_url() {        # the address to open it at, from another device
    local port=""
    [ "$PORT" = 80 ] || port=":$PORT"
    case "$ADDRESS" in
        name) printf 'http://%s' "$(name_local)" ;;
        path) printf 'http://%s%s' "$(name_local)" "$BASE" ;;     # port 80: ours, or the web server's
        *)    printf 'http://%s%s' "$(name_local)" "$port" ;;
    esac
}
has_systemd() { [ -d /run/systemd/system ] && have systemctl; }

# ── checks ─────────────────────────────────────────────────────────────────
good_port() { [[ "$1" =~ ^[0-9]{1,5}$ ]] && [ "$((10#$1))" -ge 1 ] && [ "$((10#$1))" -le 65535 ]; }
good_dir()  { [[ "$1" =~ ^/[A-Za-z0-9._/@+-]+$ ]] && [[ "$1" != *..* ]] && [[ "$1" =~ ^/[^/]+/.+ ]]; }
good_version() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; }

conf() { sed -n "s/^$1=//p" "$CONF" 2> /dev/null | head -n 1; }

look_around() {
    [ "$(uname -s)" = Linux ] || die "this installer is for Linux. On Windows use start.cmd, on macOS ./start.sh (see the README)."
    if [ -r /proc/device-tree/model ]; then
        PI_MODEL="$(tr -d '\0' < /proc/device-tree/model)"
        case "$PI_MODEL" in Raspberry*) ;; *) PI_MODEL="" ;; esac
        # the header's serial port, and the second one on GPIO8 and GPIO9 (as in hub_types.py)
        case "$PI_MODEL" in
            *"Pi 5"*|*"Module 5"*) PI_DEV=/dev/ttyAMA0 JUNO_DEV=/dev/ttyAMA3 JUNO_OVERLAY=uart3-pi5 ;;
            *"Pi 4"*|*"Module 4"*) JUNO_DEV=/dev/ttyAMA4 JUNO_OVERLAY=uart4 ;;
        esac
    fi
    if [ -r "$CONF" ]; then
        INSTALLED=1
        OLD_PORT="$(conf PORT)"
        [ -n "$PORT" ] || [ "$NEW_ADDRESS" = 1 ] || PORT="$OLD_PORT"
        [ -n "$HOST" ]    || HOST="$(conf HOST)"
        [ -n "$ADDRESS" ] || ADDRESS="$(conf ADDRESS)"
        OLD_URL="$(conf URL)"
        [ -n "$VERSION" ] || VERSION="$(conf VERSION)"
        [ -n "$SERVICE" ] || SERVICE="$(conf SERVICE)"
        [ -z "$DIR" ] || [ "$DIR" = "$(conf DIR)" ] ||
            die "ShelfKit is already installed in $(conf DIR). To move it, uninstall it first (your data can stay)."
        DIR="$(conf DIR)"
        RUN_USER="$(conf USER)"
    fi
    if [ -z "$RUN_USER" ]; then
        if [ "$(id -u)" != 0 ]; then RUN_USER="$(id -un)"
        elif [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then RUN_USER="$SUDO_USER"
        else RUN_USER=shelfkit; fi        # plain root: a user of its own, never root
    fi
    if [ "$(id -u)" != 0 ] && ! have sudo; then
        die "this needs sudo, or run it as root."
    fi
    if [ -z "$SERVICE" ]; then
        if has_systemd; then SERVICE=yes; else SERVICE=no; fi
    fi
    [ -n "$ADDRESS" ] || ADDRESS=port
    if [ -z "$PORT" ]; then
        PORT=8765
        if [ "$ADDRESS" != port ] && { [ "$OLD_PORT" = 80 ] || ! port_busy 80; }; then PORT=80; fi
    fi
    [ -n "$HOST" ]    || HOST=0.0.0.0
    [ -n "$VERSION" ] || VERSION=latest
    if [ -z "$DIR" ]; then
        if [ "$RUN_USER" = shelfkit ]; then DIR=/opt/shelfkit; else DIR="$(home_of "$RUN_USER")/ShelfKit"; fi
    fi
    check_answers
}
check_answers() {
    good_port "$PORT" || die "'$PORT' is not a port. Use a number from 1 to 65535."
    PORT=$((10#$PORT))
    good_dir "$DIR" || die "'$DIR' cannot be used. Give a full path of a folder of its own, without spaces."
    good_version "$VERSION" || die "'$VERSION' is not a version. Use latest, main, or a tag such as v1.4.0."
    case "$HOST" in 0.0.0.0|127.0.0.1) ;; *) die "unexpected address '$HOST' in $CONF" ;; esac
    case "$ADDRESS" in port|name|path) ;; *) die "'$ADDRESS' is not an address. Use port, name or path." ;; esac
    [ "$ADDRESS" != name ] || [ "$PORT" = 80 ] || die "http://$(name_local) needs port 80, and another program uses it. Use --address path or port."
    [ "$PORT" -ge 1024 ] || [ "$SERVICE" = yes ] || die "port $PORT only works as a service. Choose one from 1024."
    if [ "$SERVICE" = yes ] && ! has_systemd; then
        die "there is no systemd here, so no service can be made. Use --no-service."
    fi
}
folder_free() {     # a folder this script may use
    [ ! -e "$1" ] && return 0
    [ -e "$1/$MARK" ] && return 0
    [ -d "$1" ] && [ -z "$(as_root ls -A "$1")" ]
}

# ── serial ports ───────────────────────────────────────────────────────────
# "ttyUSB0" can be another board after a restart. The names under /dev/serial stay with the
# board (by-id), or with the USB socket when two boards call themselves the same (by-path).
stable_name() {
    local dev="$1" kind link id same=0 other
    shift
    if have udevadm; then
        id="$(udevadm info -q property -n "$dev" 2> /dev/null | sed -n 's/^ID_SERIAL=//p')"
        for other in "$@"; do
            [ -n "$id" ] && [ "$id" = "$(udevadm info -q property -n "$other" 2> /dev/null | sed -n 's/^ID_SERIAL=//p')" ] && same=$((same + 1))
        done
    fi
    for kind in by-id by-path; do
        [ "$kind" = by-id ] && [ "$same" -gt 1 ] && continue
        for link in /dev/serial/$kind/*; do
            if [ -e "$link" ] && [ "$(readlink -f "$link")" = "$(readlink -f "$dev")" ]; then
                printf '%s' "$link"
                return 0
            fi
        done
    done
    printf '%s' "$dev"
}
usb_ports() {
    local dev found=()
    for dev in /dev/ttyUSB* /dev/ttyACM*; do [ -e "$dev" ] && found+=("$dev"); done
    [ ${#found[@]} -gt 0 ] || return 0
    for dev in "${found[@]}"; do printf '%s %s\n' "$dev" "$(stable_name "$dev" "${found[@]}")"; done
}
ask_hubs() {
    local lines=() line i n
    mapfile -t lines < <(usb_ports)
    head_ "Hubs"
    if [ ${#lines[@]} = 0 ]; then
        say "No USB serial port found. Plug a hub in at any time and press Add hub on the Hubs screen."
    else
        say "USB serial ports on this computer:"
        i=1
        for line in "${lines[@]}"; do
            say "  $i) ${line%% *}  ${D}$(basename "${line#* }")${N}"
            i=$((i + 1))
        done
        while :; do
            ask "Which ones are ShelfKit hubs? Numbers, 'all' or 'none'" "$([ ${#lines[@]} = 1 ] && echo 1 || echo none)"
            HUBS=()
            case "$REPLY" in
                none|n|0) break ;;
                all) for line in "${lines[@]}"; do HUBS+=("${line#* }"); done; break ;;
            esac
            n=0
            for i in ${REPLY//,/ }; do
                if [[ "$i" =~ ^[0-9]+$ ]] && [ "$i" -ge 1 ] && [ "$i" -le ${#lines[@]} ]; then
                    line="${lines[$((i - 1))]}"
                    HUBS+=("${line#* }")
                else
                    n=1
                fi
            done
            [ "$n" = 0 ] && [ ${#HUBS[@]} -gt 0 ] && break
            say "  Please type numbers from the list, such as: 1 2"
        done
    fi
    if [ -n "$PI_MODEL" ] && yes_no "Is a Galileo hub (868/915 MHz) wired to the Pi's own pins, GPIO14 and GPIO15?" n; then
        PI_UART=1
        say "GPIO numbers (not header pins) its RESET and BOOT wires are on; 'none' when not wired."
        ask_pin "RESET" 5; PIN_RESET="$REPLY"
        ask_pin "BOOT (PB3)" 6;  PIN_BOOT="$REPLY"
    fi
    if [ -n "$JUNO_DEV" ] && yes_no "Is a Juno hub (CC2531) wired to GPIO8 and GPIO9? This turns SPI off." n; then PI_JUNO=1; fi
    # an older Pi has one serial port on its header: a Galileo or a Juno
    if [ -n "$PI_MODEL" ] && [ -z "$JUNO_DEV" ] && [ "$PI_UART" = 0 ] &&
        yes_no "Is a Juno hub (CC2531) wired to GPIO14 and GPIO15?" n; then PI_JUNO=1; fi
}
ask_pin() {
    while :; do
        ask "  $1" "$2"
        [ "$REPLY" = none ] && REPLY="" && return 0
        [[ "$REPLY" =~ ^[0-9]{1,2}$ ]] && [ "$((10#$REPLY))" -le 27 ] && REPLY=$((10#$REPLY)) && return 0
        say "  Please type a GPIO number from 0 to 27, or none."
    done
}

# ── the questions ──────────────────────────────────────────────────────────
wizard() {
    head_ "Version"
    local d=1
    [ "$VERSION" = main ] && d=2
    [ "$VERSION" != main ] && [ "$VERSION" != latest ] && d=3
    if [ "$d" = 3 ]; then
        choose "Which version?" 3 "The latest release" "The newest code (main): new things first, less tested" "Stay on $VERSION"
    else
        choose "Which version?" "$d" "The latest release (recommended)" "The newest code (main): new things first, less tested"
    fi
    case "$REPLY" in 1) VERSION=latest ;; 2) VERSION=main ;; esac

    if [ "$INSTALLED" = 0 ]; then
        head_ "Folder"
        while :; do
            ask "Install ShelfKit in" "$DIR"
            [[ "$REPLY" = "~"* ]] && REPLY="$(home_of "$RUN_USER")${REPLY#\~}"
            REPLY="${REPLY%/}"
            if ! good_dir "$REPLY"; then say "  Please give a full path of a folder of its own, without spaces."
            elif ! folder_free "$REPLY"; then say "  $REPLY exists and is not empty. Please choose another folder."
            else DIR="$REPLY"; break; fi
        done
    fi

    ask_address

    [ "$HUBS_GIVEN" = 1 ] || ask_hubs

    if has_systemd; then
        head_ "Start"
        if yes_no "Start ShelfKit now, and each time this computer starts?" "$([ "$SERVICE" = yes ] && echo y || echo n)"
        then SERVICE=yes; else SERVICE=no; fi
    fi
}
ask_port() {
    while :; do
        ask "Port" "$1"
        if ! good_port "$REPLY"; then say "  Please type a number from 1 to 65535."; continue; fi
        REPLY=$((10#$REPLY))
        if [ "$REPLY" != "$OLD_PORT" ] && port_busy "$REPLY"; then
            say "  Another program already uses port $REPLY. Please choose another one."
            continue
        fi
        PORT="$REPLY"
        return 0
    done
}
ask_address() {
    local name d=1 free=1 own
    name="$(name_local)"
    own="$PORT"
    [ "$own" != 80 ] || own=8765
    if [ "$OLD_PORT" != 80 ] && port_busy 80; then free=0; fi
    head_ "Web page"
    say "The page has no password: whoever can open it can change your tags and hubs."
    case "$ADDRESS" in name) d=2 ;; path) d=3 ;; esac
    while :; do
        choose "At which address?" "$d" \
            "http://$name:$own  a port of its own, also for behind your own reverse proxy" \
            "http://$name  just the name of this computer (port 80)" \
            "http://$name$BASE  a path, so the name stays free for other things"
        [ "$REPLY" = 2 ] && [ "$free" = 0 ] || break
        say "  Another program already uses port 80. Please choose 1 or 3."
    done
    case "$REPLY" in
        1)  ADDRESS=port
            ask_port "$own"
            d=1
            [ "$HOST" = 127.0.0.1 ] && d=2
            choose "Who may open it?" "$d" "Everyone on this network" \
                "Only this computer, for example a reverse proxy that runs on it"
            if [ "$REPLY" = 1 ]; then HOST=0.0.0.0; else HOST=127.0.0.1; fi ;;
        2)  ADDRESS=name PORT=80 HOST=0.0.0.0 ;;
        3)  ADDRESS=path HOST=0.0.0.0
            if [ "$free" = 1 ]; then
                PORT=80
            else
                say "Another web server has port 80, so ShelfKit goes behind it, on a port of its own."
                say "At the end you get the lines to add to that web server."
                ask_port "$own"
                HOST=127.0.0.1
            fi ;;
    esac
}
proxy_lines() {     # what to add to the web server that has port 80
    local at="http://127.0.0.1:$PORT"
    head_ "One more step: send $BASE on to ShelfKit"
    case "$(web_server)" in
        apache2) cat <<EOF
Run  sudo a2enmod proxy proxy_http  and add this inside <VirtualHost> of your site:

    ProxyPreserveHost On
    RedirectMatch ^$BASE\$ $BASE/
    ProxyPass        $BASE/ $at$BASE/
    ProxyPassReverse $BASE/ $at$BASE/
EOF
            ;;
        caddy) cat <<EOF
Add this to your site in /etc/caddy/Caddyfile:

    redir $BASE $BASE/
    reverse_proxy $BASE/* 127.0.0.1:$PORT
EOF
            ;;
        *) cat <<EOF
For nginx, add this inside server { } of your site (another web server needs the same):

    location = $BASE { return 301 $BASE/; }
    location $BASE/ {
        proxy_pass $at;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Forwarded-For \$remote_addr;
    }
EOF
            ;;
    esac
    say ""
    say "Then reload the web server. Only then does $(page_url) work."
}
summary() {
    local h
    head_ "Ready to install"
    say "  Version   $VERSION"
    say "  Folder    $DIR"
    say "  Runs as   $RUN_USER"
    say "  Address   $(page_url)"
    say "            port $PORT, $([ "$HOST" = 0.0.0.0 ] && echo "open to this network" || echo "reachable from this computer only")"
    say "  Service   $([ "$SERVICE" = yes ] && echo "yes, starts with the computer" || echo no)"
    for h in ${HUBS[@]+"${HUBS[@]}"}; do say "  Hub       $h"; done
    [ "$PI_JUNO" = 0 ] || say "  Hub       ${JUNO_DEV:-$PI_DEV} (Juno on the Pi's pins)"
    [ "$PI_UART" = 0 ] || say "  Hub       $PI_DEV (Galileo on the Pi's pins), RESET GPIO${PIN_RESET:- none}, BOOT GPIO${PIN_BOOT:- none}"
}

# ── the steps ──────────────────────────────────────────────────────────────
install_packages() {
    local want=()
    have git || want+=(git)
    have curl || want+=(curl)
    [ -e /etc/ssl/certs/ca-certificates.crt ] || [ -e /etc/pki/tls/certs/ca-bundle.crt ] || want+=(ca-certificates)
    python_ok || want+=(python3 python3-venv)
    # 32-bit Pi: Pillow comes without its image libraries there; this package brings them
    case "$(uname -m)" in armv6l|armv7l) dpkg -s python3-pil > /dev/null 2>&1 || want+=(python3-pil) ;; esac
    # to write a wired board's firmware over the pins in minutes instead of hours
    if [ "$PI_UART" = 1 ] && ! have cc && ! have gcc; then want+=(gcc libc6-dev); fi
    if [ "$ADDRESS" != port ] && ! have avahi-daemon && [ ! -x /usr/sbin/avahi-daemon ]; then want+=(avahi-daemon); fi
    if [ ${#want[@]} = 0 ]; then ok "Everything needed is already here"; return 0; fi
    have apt-get || die "please install these first, then run this again: ${want[*]} (Python 3.10 or newer)"
    must "Reading the package lists" as_root env DEBIAN_FRONTEND=noninteractive apt-get update
    must "Installing ${want[*]}" as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}"
    python_ok || die "ShelfKit needs Python 3.10 or newer, and this system has $(python3 --version 2>&1). Raspberry Pi OS Bookworm or newer has it."
}
make_user() {
    getent passwd "$RUN_USER" > /dev/null && return 0
    must "Making the user $RUN_USER" as_root useradd --system --create-home --home-dir "/var/lib/$RUN_USER" --shell /usr/sbin/nologin "$RUN_USER"
}
newest_release() {      # the address .../releases/latest leads to ends in the tag
    local url
    url="$(curl -fsSL -o /dev/null -w '%{url_effective}' "$REPO_URL/releases/latest")" || return 1
    [[ "$url" == */releases/tag/* ]] || return 1
    printf '%s' "${url##*/}"
}
git_() { as_user git -C "$DIR" -c advice.detachedHead=false -c user.name=ShelfKit -c user.email=shelfkit@localhost "$@"; }
get_code() {
    local ref="$1" full="$1"
    if [ ! -e "$DIR/.git" ]; then
        folder_free "$DIR" || die "$DIR exists and is not empty. Choose another folder with --dir."
        [ -d "$DIR" ] || as_root install -d -o "$RUN_USER" -g "$(id -gn "$RUN_USER")" "$DIR"
        must "Downloading ShelfKit $ref" as_user git -c advice.detachedHead=false clone --depth 1 --branch "$ref" "$REPO_URL" "$DIR"
        set_mark "$ref"
        return 0
    fi
    [ "$ref" = main ] || full="refs/tags/$ref:refs/tags/$ref"
    must "Downloading ShelfKit $ref" git_ fetch --force --depth 1 origin "$full"
    [ "$CODE_ONLY" = 1 ] || stop_service
    backup_database
    PREV_REF="$(as_user cat "$DIR/$MARK")"
    PREV="$(git_ rev-parse HEAD)"
    switch_to FETCH_HEAD || die "could not switch to $ref. You still have the version you had."
    set_mark "$ref"
}
set_mark() { printf '%s\n' "$1" | as_user tee "$DIR/$MARK" > /dev/null; }
switch_to() {       # apps and files changed on the Develop screen are set aside, then put back
    local stashed=0 done_=0
    if [ -n "$(git_ status --porcelain --untracked-files=no)" ]; then
        quietly "Setting your changed files aside" git_ stash push -m "before $1" || return 1
        stashed=1
    fi
    quietly "Switching the code" git_ checkout --detach "$1" || done_=1
    if [ "$stashed" = 1 ] && ! quietly "Putting your changed files back" git_ stash pop; then
        git_ reset --hard >> "$LOG" 2>&1
        warn "Some files you changed are different in the new version too. The new ones are in use; yours are kept:"
        say  "      git -C $DIR stash show -p"
    fi
    return "$done_"
}
go_back() {         # something failed after the code was switched
    local to="$PREV"
    [ -n "$to" ] || return 0
    PREV=""
    say ""
    if switch_to "$to"; then
        set_mark "$PREV_REF"
        warn "Back on $PREV_REF"
        if [ "$CODE_ONLY" = 0 ] && [ -e "$UNIT" ]; then as_root systemctl restart shelfkit || true; fi
    fi
}
backup_database() {     # through SQLite, so it is whole even while the server uses it
    local data="$DIR/ShelfKit-Server/data"
    as_user test -e "$data/shelfkit.db" || return 0
    must "Copying the database to data/before-update-shelfkit.db" as_user python3 -c '
import os, sqlite3, sys
data = sys.argv[1]
os.umask(0o077)
new, final = data + "/before-update.tmp", data + "/before-update-shelfkit.db"
if os.path.exists(new):
    os.remove(new)
source, copy = sqlite3.connect(data + "/shelfkit.db"), sqlite3.connect(new)
source.backup(copy)
copy.close()
source.close()
os.replace(new, final)' "$data"
}
get_python() {
    local venv="$DIR/.venv" req="$DIR/ShelfKit-Server/requirements.txt" core
    if ! as_user "$venv/bin/python" -c 'import sys, pip; sys.exit(sys.version_info < (3, 10))' > /dev/null 2>&1; then
        must "Making a Python environment" as_user python3 -m venv --clear "$venv"
    fi
    if ! as_user cmp -s "$req" "$venv/.requirements.txt"; then      # the same stamp as start.sh
        if quietly "Installing Python packages" as_user "$venv/bin/python" -m pip install --disable-pip-version-check -r "$req"; then
            as_user cp "$req" "$venv/.requirements.txt"
        else
            # the two AI packages have parts without a ready-made build for every computer
            mapfile -t core < <(sed 's/[[:space:]]*#.*//' "$req" | grep -v -E '^(anthropic|openai)|^$')
            must "Installing them without the AI services" as_user "$venv/bin/python" -m pip install --disable-pip-version-check "${core[@]}"
            warn "The packages for Claude and OpenAI could not be installed. Everything else works."
        fi
    fi
    must "Checking the Python packages" as_user "$venv/bin/python" -c 'import serial, PIL.Image, PIL.ImageFont, paho.mqtt.client'
    if [ -n "$PI_MODEL" ] && ! as_user "$venv/bin/python" -c 'import gpiod' > /dev/null 2>&1; then
        quietly "Installing GPIO support" as_user "$venv/bin/python" -m pip install --disable-pip-version-check gpiod ||
            warn "No GPIO support. Only needed when a hub or board is wired to the Pi's pins."
    fi
}
get_firmware() {        # the ready-to-flash files of a release, for the Flash screen and updates
    local tag="$1" out="$DIR/Release" sums name tmp n=0
    [ -n "$tag" ] || { warn "No release found, so no firmware files were downloaded."; return 0; }
    tmp="$(as_user mktemp -d)"
    if ! quietly "Looking up the firmware of $tag" as_user curl -fsSL -o "$tmp/SHA256SUMS.txt" "$REPO_URL/releases/download/$tag/SHA256SUMS.txt"; then
        warn "Release $tag has no firmware files. The server works without them."
        as_user rm -rf "$tmp"
        return 0
    fi
    as_user mkdir -p "$out"
    sums="$(as_user cat "$tmp/SHA256SUMS.txt" | tr -d '\r')"
    while read -r sum name; do
        name="${name#\*}"
        [[ "$name" =~ ^shelfkit-[A-Za-z0-9._-]+\.(hex|uf2)$ ]] && [[ "$sum" =~ ^[0-9a-f]{64}$ ]] || continue
        if ! as_user test -e "$out/$name"; then
            if as_user curl -fsSL -o "$tmp/$name" "$REPO_URL/releases/download/$tag/$name" >> "$LOG" 2>&1 < /dev/null &&
               [ "$(as_user sha256sum "$tmp/$name" | cut -d' ' -f1)" = "$sum" ]; then
                as_user mv "$tmp/$name" "$out/$name"
            else
                warn "$name did not arrive well, so it was left out. Run: shelfkit update"
                continue
            fi
        fi
        n=$((n + 1))
    done <<< "$sums"
    as_user rm -rf "$tmp"
    ok "Firmware files of $tag: $n, checksums checked"
}
native_platform() {     # ShelfKit-Server/native/bin/<os>-<arch>
    case "$(uname -m)" in
        aarch64|arm64)        printf 'linux-arm64' ;;
        armv7l|armv7|armv7hl) printf 'linux-armv7' ;;
        x86_64|amd64)         printf 'linux-x64' ;;
        *)                    return 1 ;;
    esac
}
get_native() {          # the compiled parts of a release (Python does the same work where one is missing, slower)
    local tag="$1" plat out archive tmp sum f n=0
    plat="$(native_platform)" && [ -n "$tag" ] || return 0
    out="$DIR/ShelfKit-Server/native/bin/$plat"
    archive="shelfkit-native-$plat.tar.gz"
    if [ "$(as_user cat "$out/.release" 2> /dev/null)" = "$tag" ]; then
        ok "Compiled parts of $tag for $plat"
        return 0
    fi
    tmp="$(as_user mktemp -d)"
    as_user mkdir -p "$out" "$tmp/new"
    if as_user curl -fsSL -o "$tmp/sums" "$REPO_URL/releases/download/$tag/SHA256SUMS-native.txt" >> "$LOG" 2>&1 < /dev/null; then
        sum="$(as_user cat "$tmp/sums" | tr -d '\r' | awk -v f="$archive" '{sub(/^\*/, "", $2)} $2 == f {print $1; exit}')"
        if [[ "$sum" =~ ^[0-9a-f]{64}$ ]] &&
           quietly "Downloading the compiled parts for $plat" as_user curl -fsSL -o "$tmp/$archive" "$REPO_URL/releases/download/$tag/$archive" &&
           [ "$(as_user sha256sum "$tmp/$archive" | cut -d' ' -f1)" = "$sum" ] &&
           as_user tar -xzf "$tmp/$archive" -C "$tmp/new" >> "$LOG" 2>&1; then
            for f in "$tmp/new"/shelfkit_*.so; do
                # moved over the old one, never written into it: the running server has that open
                if [ -f "$f" ] && as_user cp "$f" "$out/.new" && as_user mv -f "$out/.new" "$out/$(basename "$f")"; then n=$((n + 1)); fi
            done
        fi
    fi
    if [ "$n" -gt 0 ]; then
        printf '%s\n' "$tag" | as_user tee "$out/.release" > /dev/null
        ok "Compiled parts of $tag for $plat: $n, checksum checked"
    else                    # those of another version do not go with this one
        as_user rm -f "$out"/shelfkit_*.so "$out/.release"
        warn "Release $tag has no compiled parts for $plat, or they did not arrive well. The server works without them, slower."
    fi
    as_user rm -rf "$tmp"
}
write_as_root() {       # write_as_root path mode < content
    local tmp
    tmp="$(mktemp)"
    cat > "$tmp"
    as_root install -m "$2" -o root -g root "$tmp" "$1"
    rm -f "$tmp"
}
stop_service() { if has_systemd && systemctl is-active --quiet shelfkit; then as_root systemctl stop shelfkit; fi; }
write_settings() {
    local g groups="" path=""
    if [ "$ADDRESS" = path ]; then
        path=" --base-path $BASE"
        as_user grep -q -- --base-path "$DIR/ShelfKit-Server/shelfkit-server.py" ||
            die "this version of ShelfKit can't be served at $BASE yet. Choose another address, or --version main."
    fi
    write_as_root "$CONF" 644 <<EOF
# Made by the ShelfKit installer. Change it with: shelfkit configure
DIR=$DIR
USER=$RUN_USER
PORT=$PORT
HOST=$HOST
ADDRESS=$ADDRESS
URL=$([ "$ADDRESS" = port ] || page_url)
VERSION=$VERSION
SERVICE=$SERVICE
EOF
    write_as_root "$COMMAND" 755 <<EOF
#!/bin/sh
# Made by the ShelfKit installer.
set -e
installer() {
    file="\$(mktemp)"
    trap 'rm -f "\$file"' EXIT
    curl -fsSL -o "\$file" "$SCRIPT_URL"
    bash "\$file" "\$@"
}
case "\${1:-}" in
    start|stop|restart) sudo systemctl "\$1" shelfkit ;;
    status)    systemctl status shelfkit --no-pager ;;
    logs)      journalctl -u shelfkit -n 100 -f ;;
    run)       export SHELFKIT_OPEN_HUBS=1; exec "$DIR/.venv/bin/python" "$DIR/ShelfKit-Server/shelfkit-server.py" --no-browser --host $HOST --port $PORT$path ;;
    update)    shift; installer --update "\$@" ;;
    configure) shift; installer --configure "\$@" ;;
    uninstall) shift; installer --uninstall "\$@" ;;
    *) echo "usage: shelfkit start | stop | restart | status | logs | update | configure | uninstall | run"; [ -z "\${1:-}" ] || exit 1 ;;
esac
EOF
    ok "The command: shelfkit"
    for g in dialout uucp gpio; do getent group "$g" > /dev/null && groups="$groups $g"; done
    if [ "$SERVICE" = no ]; then
        if [ -e "$UNIT" ]; then remove_service; fi
        if getent group dialout > /dev/null && ! id -nG "$RUN_USER" | grep -qw dialout; then
            as_root usermod -aG dialout "$RUN_USER"
            warn "$RUN_USER may now use serial ports. Log out and in again first."
        fi
        return 0
    fi
    # KillMode=mixed: only the supervisor gets the stop signal, and it closes the server properly
    write_as_root "$UNIT" 644 <<EOF
# Made by the ShelfKit installer. Change it with: shelfkit configure
[Unit]
Description=ShelfKit server
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
SupplementaryGroups=${groups# }
WorkingDirectory=$DIR
Environment=PYTHONUNBUFFERED=1 SHELFKIT_OPEN_HUBS=1
ExecStart=$DIR/.venv/bin/python $DIR/ShelfKit-Server/shelfkit-server.py --no-browser --host $HOST --port $PORT$path
Restart=on-failure
RestartSec=5
KillMode=mixed
TimeoutStopSec=20
$([ "$PORT" -ge 1024 ] || echo "AmbientCapabilities=CAP_NET_BIND_SERVICE")

[Install]
WantedBy=multi-user.target
EOF
    as_root systemctl daemon-reload
    must "Making it start with this computer" as_root systemctl enable shelfkit
    must "Starting ShelfKit" as_root systemctl restart shelfkit
    wait_for_page
}
page_answers() { curl -fsS -o /dev/null --max-time 3 "http://127.0.0.1:$PORT/" 2> /dev/null; }
wait_for_page() {
    local i
    for i in $(seq 1 60); do        # the first start on a small Pi takes a while
        if page_answers && systemctl is-active --quiet shelfkit; then ok "The web page answers"; return 0; fi
        sleep 1
    done
    as_root journalctl -u shelfkit -n 20 --no-pager >&2 || true
    die "ShelfKit does not answer on port $PORT. Its log is above; more with: shelfkit logs"
}
setup_juno() {
    [ "$PI_JUNO" = 1 ] && [ -n "$JUNO_DEV" ] || return 0
    if [ -e "$JUNO_DEV" ]; then HUBS+=("$JUNO_DEV"); return 0; fi
    REBOOT=1
    [ -e "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
    if [ ! -e "$BOOT_CONFIG" ]; then
        warn "config.txt was not found. Add this line to it yourself: dtoverlay=$JUNO_OVERLAY"
        return 0
    fi
    if ! grep -q "^dtoverlay=$JUNO_OVERLAY" "$BOOT_CONFIG"; then
        [ -e "$BOOT_CONFIG.before-shelfkit" ] || as_root cp "$BOOT_CONFIG" "$BOOT_CONFIG.before-shelfkit"
        printf '\n[all]\n# ShelfKit: a serial port on GPIO8 and GPIO9, for the Juno hub\ndtoverlay=%s\n' "$JUNO_OVERLAY" |
            as_root tee -a "$BOOT_CONFIG" > /dev/null
        ok "The second serial port is in $BOOT_CONFIG"
    fi
    ! have raspi-config || must "Turning SPI off" as_root raspi-config nonint do_spi 1
}
setup_uart() {
    [ "$PI_UART" = 1 ] || { [ "$PI_JUNO" = 1 ] && [ -z "$JUNO_DEV" ]; } || return 0
    # Linux's console must leave the UART, or its text ends up at the hub
    if [ -e "$PI_DEV" ] && ! grep -q -E 'console=(serial0|ttyAMA|ttyS)' /proc/cmdline; then
        HUBS+=("$PI_DEV")
        return 0
    fi
    REBOOT=1
    if have raspi-config; then
        must "Turning the Pi's serial port on" as_root raspi-config nonint do_serial_hw 0
        must "Taking the login console off it" as_root raspi-config nonint do_serial_cons 1
    else
        warn "raspi-config is missing: turn the serial port on and its login console off yourself."
    fi
}
tell_address() {        # what the tags' NFC links start with; an address you set yourself stays
    local url=""
    [ "$SERVICE" = yes ] || return 0
    [ "$ADDRESS" = port ] || url="$(page_url)"
    [ "$url" != "$OLD_URL" ] || return 0
    as_user "$DIR/.venv/bin/python" - "$PORT" "$OLD_URL" "$url" <<'EOF' || warn "Set the address for tag links under Settings > Tag pages for phones."
import json, sys, urllib.request
port, old, new = sys.argv[1:4]
base = f"http://127.0.0.1:{port}"
with urllib.request.urlopen(base + "/api/state", timeout=20) as reply:
    now = json.load(reply)["prefs"].get("public_url") or ""
if now == old:
    urllib.request.urlopen(urllib.request.Request(base + "/api/prefs", json.dumps({"public_url": new}).encode(),
                                                  {"Content-Type": "application/json"}), timeout=20).close()
EOF
}
add_hubs() {            # through the server's own API, as the Add hub button does
    [ ${#HUBS[@]} -gt 0 ] || return 0
    if [ "$SERVICE" = no ]; then
        warn "Add your hubs on the Hubs screen once you have started ShelfKit."
        return 0
    fi
    as_user "$DIR/.venv/bin/python" - "$PORT" "$PIN_RESET" "$PIN_BOOT" "$PI_DEV" "$([ "$PI_JUNO" = 0 ] || echo "${JUNO_DEV:-$PI_DEV}")" "${HUBS[@]}" <<'EOF' || warn "Add the hub yourself: Hubs > Add hub."
import json, sys, urllib.error, urllib.request

base = f"http://127.0.0.1:{sys.argv[1]}"
reset, boot, galileo, juno, *hubs = sys.argv[2:]

def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read() or b"{}")

failed = False
for port in hubs:
    body = {"port": port}
    if port == juno:                # first: on an older Pi both would be on the same port
        body.update(type="juno-pi", label="Juno (Pi)")
    elif port == galileo:
        body.update(type="galileo-pi", label="Galileo (Pi)", reset=reset, boot=boot)
    done = call("/api/hubs/add", body)
    if done.get("key") and done.get("ok", True) and not done.get("error"):
        print(f"  ✓ Hub on {port}")
    elif "already used" in str(done.get("error")):
        print(f"  ✓ Hub on {port} was already there")
        continue
    else:
        failed = True
        print(f"  ! Hub on {port}: {done.get('error', 'not added')}")
        continue
    if body.get("type") == "galileo-pi" and (reset or boot):
        name = next((p["name"] for p in call("/api/gpio")["panes"] if p["key"] == done["key"]), None)
        pins = call("/api/gpio", {"panes": {name: {"reset": reset, "boot": boot}}})
        failed |= bool(pins.get("error"))
        print(f"  ! GPIO pins: {pins['error']}" if pins.get("error") else "  ✓ GPIO pins for RESET and BOOT")
sys.exit(failed)
EOF
}

# ── the end ────────────────────────────────────────────────────────────────
goodbye() {
    if [ "$SERVICE" = yes ] && ! as_user grep -q SHELFKIT_OPEN_HUBS "$DIR/ShelfKit-Server/shelfkit-server.py"; then
        warn "This version does not open your hubs by itself after a restart: press Connect all on the Hubs screen."
        say  "      The next release does. 'shelfkit update' brings it."
    fi
    local ip
    ip="$(hostname -I 2> /dev/null | awk '{print $1}')" || ip=""
    head_ "ShelfKit $(git_ describe --tags --always 2> /dev/null || true) is installed"
    if [ "$SERVICE" = no ]; then
        say "  Start it with  ${B}shelfkit run${N}"
    elif [ "$ADDRESS" = path ] && [ "$PORT" != 80 ]; then
        say "  Address        ${B}$(page_url)${N}, after the step below"
    elif [ "$HOST" = 127.0.0.1 ]; then
        say "  Open  ${B}http://127.0.0.1:$PORT${N}  (on this computer, or through your reverse proxy)"
    else
        if [ "$ADDRESS" != port ] || systemctl is-active --quiet avahi-daemon; then say "  Open  ${B}$(page_url)${N}"; fi
        [ -z "$ip" ] || say "  Open  http://$ip$([ "$PORT" = 80 ] || echo ":$PORT")$([ "$ADDRESS" != path ] || echo "$BASE")"
    fi
    say "  Update with    shelfkit update"
    say "  Its log        shelfkit logs"
    say "  More           shelfkit"
    if [ "$HOST" = 0.0.0.0 ] && have ufw && as_root ufw status 2> /dev/null | grep -q '^Status: active'; then
        warn "The firewall is on. To reach the page from other devices: sudo ufw allow $PORT/tcp"
    fi
    if [ "$REBOOT" = 1 ]; then
        warn "Restart the Pi for its serial port: sudo reboot"
        say  "      Then add the hub: Hubs > Add hub. Pick the type that says 'on the Raspberry Pi's pins'."
    fi
    if [ "$ADDRESS" = path ] && [ "$PORT" != 80 ]; then proxy_lines; fi
}
remove_service() {
    if has_systemd; then as_root systemctl disable --now shelfkit >> "$LOG" 2>&1 || true; fi
    as_root rm -f "$UNIT"
    if has_systemd; then as_root systemctl daemon-reload; fi
}
uninstall() {
    [ "$INSTALLED" = 1 ] || die "ShelfKit was not installed with this script here."
    head_ "Uninstall ShelfKit"
    [ "$YES" = 1 ] || yes_no "Remove the service and the shelfkit command?" n || { say "Nothing changed."; return 0; }
    remove_service
    as_root rm -f "$COMMAND" "$CONF"
    ok "The service and the command are gone"
    # deleting data is never a default: --yes keeps it
    if [ "$YES" = 0 ] && [ -e "$DIR/$MARK" ]; then
        say "$DIR also holds your database, tag keys and apps."
        ask "Type 'delete' to delete that folder too, or press Enter to keep it" ""
        if [ "$REPLY" = delete ]; then as_root rm -rf -- "$DIR"; ok "$DIR is deleted"; return 0; fi
    fi
    say "  Kept: $DIR"
}
run_install() {
    local tag="" ref
    if [ "$PORT" != "$OLD_PORT" ] && port_busy "$PORT"; then
        die "another program already uses port $PORT. Choose another one with --port."
    fi
    [ "$INSTALLED" = 1 ] || folder_free "$DIR" || die "$DIR exists and is not empty. Choose another folder with --dir."
    # not "sudo -v": that wants a password even where sudo itself does not, as on many a Pi
    [ "$(id -u)" = 0 ] || sudo -n true 2> /dev/null || sudo true || die "sudo is needed to install packages and the service."
    head_ "Installing"
    install_packages
    make_user
    if [ "$ACTION" = configure ] && [ "$VERSION" = "$(conf VERSION)" ] && [ -e "$DIR/$MARK" ]; then
        get_python                          # other settings, the same ShelfKit
        finish_install
        return 0
    fi
    tag="$(newest_release)" || tag=""
    if [ "$VERSION" = latest ]; then
        [ -n "$tag" ] || die "could not look up the latest release. Is the internet reachable?"
        ref="$tag"
    else
        ref="$VERSION"
        [ "$VERSION" = main ] || tag="$VERSION"
    fi
    get_code "$ref"
    get_python
    get_firmware "$tag"
    get_native "$tag"
    finish_install
}
finish_install() {
    setup_uart
    setup_juno
    write_settings
    PREV=""                                 # it runs: no way back needed
    tell_address
    add_hubs
    goodbye
}
code_only() {           # the page's Install button: no root, no service, no questions
    local tag="$VERSION"
    [ -e "$DIR/$MARK" ] || die "$DIR was not made by this installer."
    RUN_USER="$(id -un)"
    python_ok || die "ShelfKit needs Python 3.10 or newer with venv."
    [ "$VERSION" != main ] || tag="$(newest_release)" || tag=""
    get_code "$VERSION"
    get_python
    get_firmware "$tag"
    get_native "$tag"
    PREV=""
}
usage() {
    cat <<EOF
Install, update or remove the ShelfKit server on Linux.

  --yes            ask nothing, use the defaults and the options given here
  --address A      port: http://name.local:8765, also for behind a reverse proxy (default)
                   name: http://name.local     path: http://name.local/shelfkit
  --port N         port of the web page (8765; name and path use 80 when it is free)
  --local-only     only this computer can open the page
  --network        the whole network can open the page (default)
  --version V      latest (default), main, or a tag such as v1.4.0
  --dir PATH       folder to install in (~/ShelfKit)
  --hub PORT       serial port of a hub, may be repeated; "auto" takes every USB serial port
  --no-service     do not install a service
  --update         update, with the settings it has
  --configure      change the settings
  --uninstall      remove the service and the command; asks before deleting your data
EOF
}
main() {
    local line
    while [ $# -gt 0 ]; do
        case "$1" in
            --port|--address|--version|--dir|--hub) [ $# -ge 2 ] || die "$1 needs a value" ;;
        esac
        case "$1" in
            -y|--yes) YES=1 ;;
            --port) good_port "$2" || die "'$2' is not a port. Use a number from 1 to 65535."; PORT="$2"; shift ;;
            --address) ADDRESS="$2"; NEW_ADDRESS=1; shift ;;
            --version) VERSION="$2"; shift ;;
            --dir) DIR="${2%/}"; shift ;;
            --hub) HUBS_GIVEN=1
                if [ "$2" = auto ]; then while read -r _ line; do HUBS+=("$line"); done < <(usb_ports); else HUBS+=("$2"); fi
                shift ;;
            --local-only) HOST=127.0.0.1 ;;
            --network) HOST=0.0.0.0 ;;
            --no-service) SERVICE=no ;;
            --update) ACTION=update ;;
            --configure) ACTION=configure ;;
            --uninstall) ACTION=uninstall ;;
            --code-only) CODE_ONLY=1 ;;
            -h|--help) usage; return 0 ;;
            *) usage >&2; die "unknown option $1" ;;
        esac
        shift
    done
    [ "$CODE_ONLY" = 0 ] || YES=1
    if (exec < /dev/tty) 2> /dev/null; then TTY=1; fi
    [ "$ACTION" != update ] || YES=1        # an update has nothing to ask
    [ "$YES" = 1 ] || [ "$TTY" = 1 ] || die "there is no terminal to ask questions on. Add --yes to use the defaults."
    LOG="$(mktemp /tmp/shelfkit-install.XXXXXX)"
    if [ "$CODE_ONLY" = 1 ]; then
        good_dir "$DIR" && good_version "$VERSION" || die "--code-only needs --dir and --version."
        code_only
        rm -f "$LOG"
        return 0
    fi

    say "${B}ShelfKit${N}  e-paper shelf labels, on your own computer"
    look_around
    say "${D}$( . /etc/os-release 2> /dev/null; echo "${PRETTY_NAME:-Linux}"), $(uname -m)${PI_MODEL:+, $PI_MODEL}${N}"
    if [ "$ACTION" = uninstall ]; then uninstall; return 0; fi
    [ "$ACTION" = "" ] || [ "$INSTALLED" = 1 ] || die "ShelfKit is not installed yet. Run the installer without $([ "$ACTION" = update ] && echo --update || echo --configure)."
    if [ "$INSTALLED" = 1 ] && [ -z "$ACTION" ] && [ "$YES" = 0 ]; then
        choose "ShelfKit is already installed in $DIR." 1 "Update it" "Change the settings" "Uninstall it" "Stop here"
        case "$REPLY" in 1) ACTION=update ;; 2) ACTION=configure ;; 3) uninstall; return 0 ;; 4) return 0 ;; esac
    fi
    if [ "$YES" = 0 ] && [ "$ACTION" != update ]; then
        say "Press Enter to take the answer in brackets."
        wizard
        summary
        yes_no "Go ahead?" y || { say "Nothing changed."; return 0; }
    fi
    run_install
    rm -f "$LOG"
}

main "$@"

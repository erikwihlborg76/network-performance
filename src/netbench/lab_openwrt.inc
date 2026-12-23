# Fixed OpenWrt helper. stdin carries a small protocol, never commands.
# Device-side shell is BusyBox ash. The CLI itself is Python.
exec 2>/dev/null
export LC_ALL=C

get_uci() { uci -q get "$1"; }
sections() {
    uci -q -X show "$1" | sed -n "s/^$1\.\([A-Za-z0-9_][A-Za-z0-9_]*\)=$2$/\1/p"
}
json_value() { printf '%s' "$1" | jsonfilter -e "$2"; }
emit() {
    [ -n "$2" ] && printf '%s\t%s\n' "$1" "$(printf '%s' "$2" | tr '\r\n\t' '   ')"
    return 0
}
section_name() { case "$1" in ''|*[!A-Za-z0-9_]*) return 1;; esac; }
interface_name() { case "$1" in ''|*[!A-Za-z0-9_.-]*) return 1;; esac; }
band_of() {
    case "$(get_uci "wireless.$1.band")" in
        2g) printf 2g; return;; 5g) printf 5g; return;; '') ;;
        *) return 1;;
    esac
    case "$(get_uci "wireless.$1.hwmode")" in
        11g|11b|g|b) printf 2g;; 11a|a) printf 5g;; *) return 1;;
    esac
}
select_radio() (
    wanted="$1"; pinned="$2"; selected=
    for item in $(sections wireless wifi-device); do
        [ "$pinned" = auto ] || [ "$pinned" = "$item" ] || continue
        [ "$(band_of "$item")" = "$wanted" ] || continue
        [ -z "$selected" ] || exit 1
        selected="$item"
    done
    [ -n "$selected" ] || exit 1
    case "$(get_uci "wireless.$selected.type")" in
        mac80211) ;;
        mtwifi) [ -f /lib/netifd/wireless/mtwifi.sh ] || exit 1 ;;
        *) exit 1 ;;
    esac
    printf '%s' "$selected"
)
ap_sections() (
    for item in $(sections wireless wifi-iface); do
        [ "$(get_uci "wireless.$item.device")" = "$1" ] || continue
        [ "$(get_uci "wireless.$item.mode")" = ap ] || continue
        printf '%s\n' "$item"
    done
)
select_ap() (
    pinned="$2"; ssid="$3"; selected=
    set -- $(ap_sections "$1")
    if [ "$pinned" = auto ] && [ "$#" -eq 1 ]; then
        printf '%s' "$1"
        exit 0
    fi
    for item do
        if [ "$pinned" = auto ]; then
            [ "$(get_uci "wireless.$item.ssid")" = "$ssid" ] || continue
            [ -z "$selected" ] || exit 1
        else
            [ "$pinned" = "$item" ] || continue
        fi
        selected="$item"
    done
    [ -n "$selected" ] || exit 1
    printf '%s' "$selected"
)
ap_choices() (
    emit ap_radio "$1"
    for item in $(ap_sections "$1"); do
        emit ap_interface "$item"
    done
)
uci_line() (
    option="$1"; value="$2"
    printf 'set wireless.%s=' "$option"
    printf "'"
    while [ "${value#*\'}" != "$value" ]; do
        printf '%s%s' "${value%%\'*}" "'\\''"
        value="${value#*\'}"
    done
    printf "%s'\n" "$value"
)
stage_band() {
    uci_line "$1.channel" "$3"
    uci_line "$1.htmode" "$4"
    uci_line "$1.disabled" 0
    [ "$country" = keep ] || uci_line "$1.country" "$country"
    uci_line "$2.encryption" "$5"
    uci_line "$2.ssid" "$6"
    uci_line "$2.key" "$7"
    uci_line "$2.disabled" 0
}
staged_uci() { uci -q -c "$scratch/conf" -t "$scratch/delta" "$@"; }
check_band() {
    [ "$(staged_uci get "wireless.$1.channel")" = "$3" ] &&
    [ "$(staged_uci get "wireless.$1.htmode")" = "$4" ] &&
    [ "$(staged_uci get "wireless.$1.disabled")" = 0 ] &&
    [ "$(staged_uci get "wireless.$2.disabled")" = 0 ] &&
    [ "$(staged_uci get "wireless.$2.encryption")" = "$5" ] &&
    [ "$(staged_uci get "wireless.$2.ssid")" = "$6" ] &&
    [ "$(staged_uci get "wireless.$2.key")" = "$7" ] &&
    { [ "$country" = keep ] || [ "$(staged_uci get "wireless.$1.country")" = "$country" ]; }
}
wireless_state() { ubus call network.wireless status; }
ap_ready() (
    radio="$1"; section="$2"; channel="$3"
    [ "$(json_value "$state" "@.$radio.up")" = true ] || exit 1
    [ "$(json_value "$state" "@.$radio.pending")" != true ] || exit 1
    iface="$(json_value "$state" "@.$radio.interfaces[@.section=\"$section\"].ifname")"
    interface_name "$iface" || exit 1
    [ -d "/sys/class/net/$iface" ] || exit 1
    flags="$(cat "/sys/class/net/$iface/flags")"
    case "$flags" in 0x*) flags="${flags#0x}";; *) exit 1;; esac
    case "$flags" in ''|*[!0-9a-fA-F]*) exit 1;; esac
    [ "$((0x$flags & 1))" -ne 0 ] || exit 1
    status="$(ubus call "hostapd.$iface" get_status)"
    hostapd_status="$(json_value "$status" '@.status')"
    verification=netifd-and-channel
    if [ "$(get_uci "wireless.$radio.type")" = mac80211 ] || [ -n "$hostapd_status" ]; then
        [ "$hostapd_status" = ENABLED ] || exit 1
        verification=hostapd-enabled
    fi
    actual="$(json_value "$status" '@.channel')"
    if [ -z "$actual" ]; then
        actual="$(iw dev "$iface" info | awk '$1=="channel"{print $2; exit}')"
    fi
    if [ -z "$actual" ]; then
        info="$(ubus call iwinfo info "{\"device\":\"$iface\"}")"
        actual="$(json_value "$info" '@.channel')"
        mode="$(json_value "$info" '@.mode')"
        case "$mode" in ''|Master|AP) ;; *) exit 1;; esac
    fi
    case "$actual" in ''|*[!0-9]*) exit 1;; esac
    [ "$actual" -gt 0 ] && { [ "$channel" = auto ] || [ "$actual" = "$channel" ]; } || exit 1
    printf '%s %s %s' "$iface" "$actual" "$verification"
)
no_pending_changes() {
    for config in wireless network firewall sqm; do
        [ -z "$(uci -q changes "$config")" ] || return 1
    done
}
start_radio() { ubus call network.wireless up "{\"device\":\"$1\"}"; }
restore_wireless() {
    [ "$changed" = yes ] || return 0
    changed=no
    cmp -s /etc/config/wireless "$scratch/conf/wireless" || return 1
    candidate="$(mktemp /etc/config/.netbench-wireless.XXXXXX)" || return 1
    cat "$scratch/original" >"$candidate" &&
        mv -f "$candidate" /etc/config/wireless &&
        wifi reload >/dev/null
}
apply_wireless() (
    IFS= read -r country && IFS= read -r wait_seconds &&
    IFS= read -r requested24 && IFS= read -r bss24 && IFS= read -r channel24 &&
    IFS= read -r mode24 && IFS= read -r enc24 && IFS= read -r ssid24 && IFS= read -r key24 &&
    IFS= read -r requested5 && IFS= read -r bss5 && IFS= read -r channel5 &&
    IFS= read -r mode5 && IFS= read -r enc5 && IFS= read -r ssid5 && IFS= read -r key5 || exit 20

    [ "$(id -u)" = 0 ] && [ -f /etc/config/wireless ] || exit 21
    command -v jsonfilter >/dev/null && command -v wifi >/dev/null || exit 21
    for value in "$requested24" "$bss24" "$requested5" "$bss5"; do section_name "$value" || exit 20; done
    case "$country" in keep|[A-Z][A-Z]) ;; *) exit 20;; esac
    case "$wait_seconds" in ''|*[!0-9]*) exit 20;; esac
    [ "$wait_seconds" -ge 30 ] && [ "$wait_seconds" -le 600 ] || exit 20
    radio24="$(select_radio 2g "$requested24")" || exit 22
    radio5="$(select_radio 5g "$requested5")" || exit 23
    ap24="$(select_ap "$radio24" "$bss24" "$ssid24")" || { ap_choices "$radio24"; exit 24; }
    ap5="$(select_ap "$radio5" "$bss5" "$ssid5")" || { ap_choices "$radio5"; exit 25; }
    if [ "$country" = keep ] && [ "$channel5" = 100 ] && [ -z "$(get_uci "wireless.$radio5.country")" ]; then
        exit 26
    fi

    umask 077
    lock=/tmp/netbench-wifi-apply.lock
    mkdir "$lock" || exit 27
    scratch=; candidate=; changed=no
    trap 'if [ -n "$candidate" ]; then rm -f -- "$candidate"; fi
          if [ -n "$scratch" ]; then rm -rf -- "$scratch"; fi
          rmdir "$lock"' EXIT
    trap 'restore_wireless; exit 32' HUP INT TERM
    no_pending_changes || exit 27
    scratch="$(mktemp -d /tmp/netbench-wifi.XXXXXX)" || exit 27
    mkdir "$scratch/conf" "$scratch/delta" || exit 27
    cp /etc/config/wireless "$scratch/original" &&
        cp "$scratch/original" "$scratch/conf/wireless" || exit 27
    {
        stage_band "$radio24" "$ap24" "$channel24" "$mode24" "$enc24" "$ssid24" "$key24"
        stage_band "$radio5" "$ap5" "$channel5" "$mode5" "$enc5" "$ssid5" "$key5"
    } | staged_uci batch >/dev/null || exit 28
    check_band "$radio24" "$ap24" "$channel24" "$mode24" "$enc24" "$ssid24" "$key24" &&
        check_band "$radio5" "$ap5" "$channel5" "$mode5" "$enc5" "$ssid5" "$key5" || exit 28
    staged_uci commit wireless >/dev/null &&
        check_band "$radio24" "$ap24" "$channel24" "$mode24" "$enc24" "$ssid24" "$key24" &&
        check_band "$radio5" "$ap5" "$channel5" "$mode5" "$enc5" "$ssid5" "$key5" || exit 28
    cmp -s /etc/config/wireless "$scratch/original" && no_pending_changes || exit 27
    candidate="$(mktemp /etc/config/.netbench-wireless.XXXXXX)" || exit 28
    cat "$scratch/conf/wireless" >"$candidate" && mv -f "$candidate" /etc/config/wireless || exit 28
    changed=yes
    if wifi reload >/dev/null && start_radio "$radio24" >/dev/null && start_radio "$radio5" >/dev/null; then
        until [ "$wait_seconds" -le 0 ]; do
            state="$(wireless_state)"
            if live24="$(ap_ready "$radio24" "$ap24" "$channel24")" &&
                    live5="$(ap_ready "$radio5" "$ap5" "$channel5")"; then
                printf 'ready\t2.4 GHz\t%s\t%s\nready\t5 GHz\t%s\t%s\n' "$radio24" "$live24" "$radio5" "$live5"
                exit 0
            fi
            sleep 2
            wait_seconds=$((wait_seconds - 2))
        done
    fi
    if restore_wireless; then exit 31; else exit 32; fi
)

runtime() (
    role="$1"
    board="$(ubus call system board)"
    for key in distribution version revision description target; do
        emit "board.$key" "$(json_value "$board" "@.release.$key")"
    done
    for key in board_name model kernel; do
        emit "board.$key" "$(json_value "$board" "@.$key")"
    done
    for key in ID VERSION_ID BUILD_ID PRETTY_NAME; do
        emit "os.$key" "$(sed -n "s/^$key=//p" /etc/os-release | head -n 1)"
    done
    for key in ID RELEASE REVISION DESCRIPTION; do
        emit "release.$key" "$(sed -n "s/^DISTRIB_$key=//p" /etc/openwrt_release | head -n 1)"
    done
    if ubus list milkflint.tuning | grep -Fxq milkflint.tuning; then
        emit brand.milkflint milkflint.tuning
    fi
    for module in mt76 mt7915e mt7996e mt7921e mt7925e mt_wifi mtk_warp mtkhnat; do
        [ ! -d "/sys/module/$module" ] || emit "module.$module" loaded
        [ ! -r "/sys/module/$module/parameters/wed_enable" ] ||
            emit "wed.$module" "$(cat "/sys/module/$module/parameters/wed_enable")"
    done
    if [ -r /sys/kernel/debug/hnat/whnat_interface ]; then
        emit wed.vendor_interfaces "$(head -c 2048 /sys/kernel/debug/hnat/whnat_interface)"
    fi
    if [ -d /proc/warp_ctrl ]; then emit wed.warp_registered yes; fi
    for radio in $(sections wireless wifi-device); do
        for key in type band channel htmode country txpower whnat disabled; do
            emit "radio.$radio.$key" "$(get_uci "wireless.$radio.$key")"
        done
    done
    state="$(wireless_state)"
    for iface in $(json_value "$state" '@.*.interfaces[*].ifname'); do
        interface_name "$iface" || continue
        driver="$(readlink "/sys/class/net/$iface/device/driver")"
        if [ -z "$driver" ]; then
            driver="$(readlink "/sys/class/net/$iface/phy80211/device/driver")"
        fi
        emit "bss.$iface.driver" "${driver##*/}"
        info="$(iw dev "$iface" info)"
        if [ -n "$info" ]; then
            emit "bss.$iface.channel" "$(printf '%s\n' "$info" | awk '$1=="channel"{print $2; exit}')"
            emit "bss.$iface.width_mhz" "$(printf '%s\n' "$info" | awk '$1=="channel"{for(i=4;i<NF;i++) if($i=="width:"){print $(i+1);exit}}')"
            emit "bss.$iface.tx_power_dbm" "$(printf '%s\n' "$info" | awk '$1=="txpower"{print $2; exit}')"
        else
            info="$(ubus call iwinfo info "{\"device\":\"$iface\"}")"
            emit "bss.$iface.channel" "$(json_value "$info" '@.channel')"
            emit "bss.$iface.tx_power_dbm" "$(json_value "$info" '@.txpower')"
        fi
    done
    if [ "$role" = router ]; then
        wan="$(ubus call network.interface.wan status)"
        emit wan_device "$(json_value "$wan" '@.l3_device')"
        for key in flow_offloading flow_offloading_hw; do
            emit "firewall.$key" "$(get_uci "firewall.@defaults[0].$key")"
        done
        emit sqm_service "$(if /etc/init.d/sqm enabled >/dev/null; then printf enabled; fi)"
        for queue in $(sections sqm queue); do
            for key in enabled interface download upload qdisc script linklayer overhead; do
                emit "sqm.$queue.$key" "$(get_uci "sqm.$queue.$key")"
            done
        done
        emit qdiscs "$(tc -j qdisc show)"
    fi
    return 0
)

printf '%s\n' NETBENCH_READY
while IFS= read -r command; do
    case "$command" in
        apply) apply_wireless; rc=$? ;;
        runtime-ap) runtime ap; rc=$? ;;
        runtime-router) runtime router; rc=$? ;;
        station)
            if IFS= read -r peer; then
                if [ "$peer" = none ] || printf '%s\n' "$peer" | grep -Eq '^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$'; then
                    ap_snapshot "$peer"; rc=$?
                else rc=20; fi
            else rc=20; fi ;;
        *) rc=20 ;;
    esac
    printf 'NETBENCH_END\t%s\n' "$rc"
done

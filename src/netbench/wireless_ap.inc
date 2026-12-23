# Read-only OpenWrt payload executed with the device's BusyBox shell.
# Arguments have already been validated locally. Only allowlisted fields leave the AP.
peer="$1"
state="$(ubus call network.wireless status 2>/dev/null)" || exit 3
names="$(printf '%s' "$state" | jsonfilter -e '@.*.interfaces[*].ifname' 2>/dev/null)"
[ -n "$names" ] || exit 4
for iface in $names; do
    case "$iface" in ''|*[!a-zA-Z0-9._-]*) continue ;; esac
    printf 'interface\t%s\n' "$iface"
    section="$(printf '%s' "$state" | jsonfilter -e "@.*.interfaces[@.ifname=\"$iface\"].section" 2>/dev/null | head -n 1)"
    case "$section" in ''|*[!a-zA-Z0-9_]*) section= ;; esac
    if [ -n "$section" ]; then
        radio="$(uci -q get "wireless.$section.device")"
        case "$radio" in ''|*[!a-zA-Z0-9_]*) radio= ;; esac
        for key in encryption wmm ieee80211k ieee80211v ieee80211r bss_transition band_steering; do
            value="$(uci -q get "wireless.$section.$key")" && printf 'cfg_%s\t%s\n' "$key" "$value"
        done
        if [ -n "$radio" ]; then
            printf 'cfg_radio\t%s\n' "$radio"
            for key in type country band channel htmode txpower; do
                value="$(uci -q get "wireless.$radio.$key")" && printf 'cfg_%s\t%s\n' "$key" "$value"
            done
        fi
    fi
    info="$(iw dev "$iface" info 2>/dev/null)"
    if [ -n "$info" ]; then
        printf '%s\n' "$info" | awk '
            $1 == "addr" {print "bssid\t" $2}
            $1 == "channel" {gsub(/[^0-9]/,"",$3); print "channel\t" $2; print "frequency_mhz\t" $3;
                for (i=4;i<NF;i++) if ($i=="width:") print "width_mhz\t" $(i+1);
                for (i=4;i<NF;i++) if ($i=="center1:") print "center_frequency_mhz\t" $(i+1)}
            $1 == "txpower" { print "tx_power_dbm\t" $2 }'
        count="$(iw dev "$iface" station dump 2>/dev/null)" &&
            printf '%s\n' "$count" | awk '/^Station / {n++} END {print "station_count\t" n+0}'
        if [ "$peer" != none ]; then
            iw dev "$iface" station get "$peer" 2>/dev/null | awk '
                $1=="tx" && $2=="retries:" {print "station_tx_retries\t" $3}
                $1=="tx" && $2=="failed:" {print "station_tx_failed\t" $3}'
        fi
        phy="$(printf '%s\n' "$info" | awk '$1=="wiphy" {print "phy" $2}')"
        iw phy "$phy" info 2>/dev/null | awk -v channel="$(printf '%s\n' "$info" | awk '$1=="channel"{print $2}')" '
            $4=="[" channel "]" { selected=1; next }
            selected && /DFS state:/ { print "dfs_state\t" $3 }
            selected && /DFS CAC time:/ { print "dfs_cac_time_ms\t" $4; exit }
            selected && /\* [0-9]+ MHz/ { exit }'
    else
        # rpcd iwinfo is optional on vendor builds. It returns data supported by the installed backend.
        info="$(ubus call iwinfo info "{\"device\":\"$iface\"}" 2>/dev/null)"
        if [ -n "$info" ]; then
            for key in bssid channel frequency txpower htmode; do
                value="$(printf '%s' "$info" | jsonfilter -e "@.$key" 2>/dev/null)"
                [ -z "$value" ] || printf '%s\t%s\n' "$key" "$value"
            done
        fi
    fi
    driver="$(readlink "/sys/class/net/$iface/device/driver" 2>/dev/null)"
    [ -z "$driver" ] || printf 'driver\t%s\n' "${driver##*/}"
done
exit 0

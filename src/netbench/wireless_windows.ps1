# Fixed, read-only host observation. The target is a validated numeric address.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $rows = @(Find-NetRoute -RemoteIPAddress '__TARGET__')
    $route = @($rows | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_NetRoute' })
    $source = @($rows | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_NetIPAddress' })
    if ($route.Count -ne 1 -or $source.Count -ne 1 -or $route[0].InterfaceIndex -ne $source[0].InterfaceIndex) {
        @{ state='ambiguous' } | ConvertTo-Json -Compress
        return
    }
    $r = $route[0]
    $targetIsIPv6 = '__TARGET__'.Contains(':')
    $result = @{
        state='unknown'; source_ip=$source[0].IPAddress; gateway=$r.NextHop; interface_index=$r.InterfaceIndex
        other_default_routes=@(Get-NetRoute -AddressFamily $r.AddressFamily -DestinationPrefix $(if ($targetIsIPv6) { '::/0' } else { '0.0.0.0/0' }) -ErrorAction SilentlyContinue |
            Where-Object { $_.InterfaceIndex -ne $r.InterfaceIndex } | Select-Object -ExpandProperty InterfaceIndex -Unique).Count
    }
    $a = @(Get-NetAdapter -IncludeHidden | Where-Object { $_.ifIndex -eq $r.InterfaceIndex })
    if ($a.Count -ne 1) { $result.state='ambiguous'; $result | ConvertTo-Json -Compress; return }
    $a = $a[0]
    $result.adapter = [string]$a.InterfaceDescription
    $result.interface = [string]$a.Name
    $result.driver = [string]$a.DriverVersion
    $result.tx_link_mbps = if ($a.TransmitLinkSpeed) { $a.TransmitLinkSpeed / 1000000.0 } else { $null }
    $result.rx_link_mbps = if ($a.ReceiveLinkSpeed) { $a.ReceiveLinkSpeed / 1000000.0 } else { $null }
    $result.adapter_id = [string]$a.InterfaceGuid
    $result.client_mac = ([string]$a.MacAddress).Replace('-', ':')
    $result.physical_ethernet = [bool]($a.HardwareInterface -and [int]$a.NdisPhysicalMedium -eq 14)
    if ('__MODE__' -eq 'route') {
        $result.state = if ($result.physical_ethernet) { 'ethernet' } else { 'not-ethernet' }
        $result.Remove('client_mac')
        $result | ConvertTo-Json -Compress
        return
    }
    # NDIS physical media values 1 and 9 are wireless LAN and native 802.11.
    if (-not $a.HardwareInterface) { $result.state='virtual'; $result | ConvertTo-Json -Compress; return }
    if ([int]$a.NdisPhysicalMedium -notin @(1,9)) { $result.state='non-wifi'; $result | ConvertTo-Json -Compress; return }
    $result.state='wireless'
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BenchmarkWifi {
    [StructLayout(LayoutKind.Sequential)] public struct Ssid {
        public uint Length;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst=32)] public byte[] Bytes;
    }
    [StructLayout(LayoutKind.Sequential)] public struct Association {
        public Ssid Ssid; public uint BssType;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst=6)] public byte[] Bssid;
        public uint Phy, PhyIndex, Quality, RxRate, TxRate;
    }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] public struct Connection {
        public uint State, Mode;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=256)] public string Profile;
        public Association Link;
        public uint SecurityEnabled, OneXEnabled, Auth, Cipher;
    }
    [DllImport("wlanapi.dll")] static extern uint WlanOpenHandle(uint version, IntPtr reserved, out uint negotiated, out IntPtr handle);
    [DllImport("wlanapi.dll")] static extern uint WlanCloseHandle(IntPtr handle, IntPtr reserved);
    [DllImport("wlanapi.dll")] static extern uint WlanQueryInterface(IntPtr handle, ref Guid guid, uint opcode, IntPtr reserved, out uint size, out IntPtr data, IntPtr type);
    [StructLayout(LayoutKind.Sequential)] public struct Bss {
        public Ssid Ssid; public uint PhyId;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst=6)] public byte[] Bssid;
        public uint BssType, PhyType; public int Rssi; public uint Quality;
        public byte InDomain; public ushort BeaconPeriod;
        public ulong Timestamp, HostTimestamp;
        public ushort Capability; public uint Frequency, RateCount;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst=126)] public ushort[] Rates;
        public uint IeOffset, IeSize;
    }
    [DllImport("wlanapi.dll")] static extern uint WlanGetNetworkBssList(IntPtr handle, ref Guid guid, IntPtr ssid, uint bssType,
        [MarshalAs(UnmanagedType.Bool)] bool security, IntPtr reserved, out IntPtr list);
    [DllImport("wlanapi.dll")] static extern void WlanFreeMemory(IntPtr data);
    // Inspect the existing BSS cache. This does not start a scan.
    static uint? Frequency(IntPtr handle, Guid guid, byte[] bssid) {
        IntPtr list;
        if(WlanGetNetworkBssList(handle, ref guid, IntPtr.Zero, 3, false, IntPtr.Zero, out list)!=0) return null;
        try {
            int size=Marshal.ReadInt32(list); int count=Marshal.ReadInt32(list,4);
            int stride=Marshal.SizeOf(typeof(Bss));
            if(size<8 || count<0 || count>(size-8)/stride) return null;
            string address=BitConverter.ToString(bssid);
            for(int i=0;i<count;i++) {
                Bss row=(Bss)Marshal.PtrToStructure(IntPtr.Add(list,8+i*stride),typeof(Bss));
                if(BitConverter.ToString(row.Bssid)==address && row.Frequency>0) return row.Frequency/1000u;
            }
            return null;
        } finally { WlanFreeMemory(list); }
    }
    public static object Read(Guid guid) {
        IntPtr handle; uint negotiated;
        uint error=WlanOpenHandle(2, IntPtr.Zero, out negotiated, out handle);
        if(error!=0) return new { error=error };
        try {
            IntPtr data; uint size;
            error=WlanQueryInterface(handle, ref guid, 7, IntPtr.Zero, out size, out data, IntPtr.Zero);
            if(error!=0) return new { error=error };
            Connection c;
            try { c=(Connection)Marshal.PtrToStructure(data, typeof(Connection)); }
            finally { WlanFreeMemory(data); }
            return new {
                connected=c.State==1, ssid=Convert.ToBase64String(c.Link.Ssid.Bytes,0,(int)Math.Min(32u,c.Link.Ssid.Length)),
                bssid=BitConverter.ToString(c.Link.Bssid).Replace("-",":").ToLowerInvariant(),
                phy=c.Link.Phy, quality_percent=c.Link.Quality, rx_rate_mbps=c.Link.RxRate/1000.0,
                tx_rate_mbps=c.Link.TxRate/1000.0, auth=c.Auth, cipher=c.Cipher,
                channel=QueryInt(handle, guid, 8), rssi_dbm=QueryInt(handle, guid, 0x10000102),
                frequency_mhz=Frequency(handle, guid, c.Link.Bssid)
            };
        } finally { WlanCloseHandle(handle, IntPtr.Zero); }
    }
    static int? QueryInt(IntPtr handle, Guid guid, uint opcode) {
        IntPtr data; uint size;
        if(WlanQueryInterface(handle, ref guid, opcode, IntPtr.Zero, out size, out data, IntPtr.Zero)!=0) return null;
        try { return size>=4 ? (int?)Marshal.ReadInt32(data) : null; }
        finally { WlanFreeMemory(data); }
    }
}
'@
    $result.link = [BenchmarkWifi]::Read([guid]$a.InterfaceGuid)
    $result | ConvertTo-Json -Depth 4 -Compress
} catch {
    @{ state='unavailable'; error='Windows route, adapter or Native Wi-Fi query failed' } | ConvertTo-Json -Compress
}

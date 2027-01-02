# Enable Wake-on-LAN on a Windows box. Run ELEVATED (admin PowerShell) on the box itself.
#   powershell -ExecutionPolicy Bypass -File enable-wol-windows.ps1
# BIOS/UEFI still has the final say: enable "Wake on LAN" / "Power On by PCI-E" there too.

$ErrorActionPreference = 'Stop'

# Drivers spell the same two states differently: Intel's I219-LM offers Off/On for "Energy
# Efficient Ethernet" where others offer Disabled/Enabled, and a value the property does not list
# is refused ("No matching display value found"), which left EEE on when elite was onboarded.
# $Wanted is the list of spellings a setting names, in order of preference. Return the first one
# this property lists, in the driver's own casing; failing those, the Off/On counterpart of each,
# so a setting that names only Disabled/Enabled still lands on a driver that says Off/On. When
# the property lists none of them, return the first wanted spelling, so the Set call below
# reports the valid values itself.
function Resolve-DisplayValue {
  param($Property, [string[]] $Wanted)
  $valid = @($Property.ValidDisplayValues)
  $synonyms = @{ 'Disabled' = 'Off'; 'Enabled' = 'On' }
  $candidates = @($Wanted) + @($Wanted | ForEach-Object { $synonyms[$_] } | Where-Object { $_ })
  foreach ($candidate in $candidates) {
    $match = $valid | Where-Object { $_ -eq $candidate } | Select-Object -First 1
    if ($match) { return $match }
  }
  return $Wanted[0]
}

Write-Host "== Ethernet adapters =="
Get-NetAdapter -Physical | Where-Object { $_.MediaType -eq '802.3' } | Format-Table Name, Status, MacAddress

# 1. Disable Fast Startup — hybrid shutdown leaves most NICs unable to wake from S5.
Write-Host "`n== Disabling Fast Startup =="
Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' `
                 -Name HiberbootEnabled -Value 0 -Type DWord
Write-Host "HiberbootEnabled = 0"

foreach ($nic in Get-NetAdapter -Physical | Where-Object { $_.MediaType -eq '802.3' }) {
  Write-Host "`n== $($nic.Name) =="

  # 2. Power management: let the device wake the machine, and only on a magic packet.
  Enable-NetAdapterPowerManagement -Name $nic.Name -WakeOnMagicPacket -ErrorAction SilentlyContinue
  $pm = Get-NetAdapterPowerManagement -Name $nic.Name
  $pm.WakeOnMagicPacket = 'Enabled'
  $pm.WakeOnPattern = 'Disabled'
  $pm.DeviceSleepOnDisconnect = 'Disabled'
  Set-NetAdapterPowerManagement -InputObject $pm
  Get-NetAdapterPowerManagement -Name $nic.Name |
    Format-List WakeOnMagicPacket, WakeOnPattern, DeviceSleepOnDisconnect

  # 3. Vendor advanced properties — names vary by driver; set whichever exist. Only a magic
  # packet may wake the machine; pattern and link triggers are disabled with the power savers.
  # A value is a list where drivers spell it differently, and the first one this driver lists is
  # the one set: Intel's I219 takes Energy Efficient Ethernet as Off/On, and refused 'Disabled'.
  $advancedSettings = [ordered]@{
    'Wake on Magic Packet'      = @('Enabled')
    'Wake on pattern match'     = @('Disabled')
    'WakeOnLink'                = @('Disabled')
    'Energy Efficient Ethernet' = @('Disabled', 'Off')
    'Green Ethernet'            = @('Disabled')
    'Ultra Low Power Mode'      = @('Disabled')
  }
  foreach ($kw in $advancedSettings.Keys) {
    $p = Get-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $kw -ErrorAction SilentlyContinue
    if ($p) {
      $val = Resolve-DisplayValue $p $advancedSettings[$kw]   # none listed: the driver says so below
      try {
        Set-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $kw -DisplayValue $val
        Write-Host "  $kw -> $val"
      } catch { Write-Warning "  $kw : could not set ($val): $($_.Exception.Message)" }
    }
  }

  # 4. Shutdown WoL (Intel/Realtek): keep the NIC powered in S5.
  foreach ($kw in 'Shutdown Wake-On-Lan', 'Shutdown Wake Up', 'Wake on Magic Packet from power off state') {
    $p = Get-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $kw -ErrorAction SilentlyContinue
    if ($p) {
      $val = Resolve-DisplayValue $p 'Enabled'
      try {
        Set-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $kw -DisplayValue $val
        Write-Host "  $kw -> $val"
      } catch { Write-Warning "  $kw : could not enable ($val): $($_.Exception.Message)" }
    }
  }
}

Write-Host "`n== Devices currently armed to wake the system =="
powercfg /devicequery wake_armed

# The settings above can all take and an adapter still not be one Windows can arm to wake the
# system: a Modern Standby box's Ethernet adapter can be missing from the programmable list
# (elite's I219-LM was, ludics#1466), and that box then woke only through the firmware's own Wake
# On LAN, from a full shutdown. The list says what Windows can configure, not which states the
# NIC wakes from, so this is a warning per adapter rather than a verdict: say it rather than end on
# a bare "Done", and let the observed wakes decide the box's wakes_from row.
$programmable = @(powercfg /devicequery wake_programmable | ForEach-Object { $_.Trim() } | Where-Object { $_ })
foreach ($nic in Get-NetAdapter -Physical | Where-Object { $_.MediaType -eq '802.3' }) {
  if ($programmable -notcontains $nic.InterfaceDescription) {
    Write-Warning ("$($nic.Name) ($($nic.InterfaceDescription)) is not a programmable wake device, so Windows cannot arm it. " +
      "If wake-lab wakes this box through it, test a wake from sleep and from hibernate before relying on either, " +
      "and give the box a wakes_from row in the wake-lab site file listing only the states that woke it (on elite: down).")
  }
}

Write-Host "`nDone. Shut down fully (shutdown /s /t 0), then test from the Mac:"
Write-Host "  ~/bin/wake-lab.sh --wait <box>"

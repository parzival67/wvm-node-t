# PowerShell script to configure Windows Firewall for WVM Fleet Monitor application
# This script requires Administrator privileges

param(
    [string]$Action = "add"  # "add" or "remove"
)

# Check if running as administrator
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "ERROR: This script must be run as Administrator!" -ForegroundColor Red
    Write-Host "Please run Command Prompt as Administrator and try again."
    exit 1
}

$appName = "WVM Fleet Monitor"
$tcpPort = 8082
$udpPort = 12345
$ruleTcpIn = "WVM-Fleet-TCP-In"
$ruleTcpOut = "WVM-Fleet-TCP-Out"
$ruleUdpIn = "WVM-Fleet-UDP-In"
$ruleUdpOut = "WVM-Fleet-UDP-Out"

Write-Host "================================================" -ForegroundColor Cyan
Write-Host "WVM Fleet Monitor Firewall Configuration" -ForegroundColor Cyan
Write-Host "================================================" -ForegroundColor Cyan
Write-Host ""

if ($Action -eq "add") {
    Write-Host "Adding firewall rules for $appName..." -ForegroundColor Yellow
    
    try {
        # TCP Inbound
        Write-Host "  - Adding TCP Inbound rule (port $tcpPort)..." -ForegroundColor Gray
        New-NetFirewallRule -DisplayName $ruleTcpIn `
            -Description "Allow $appName OTA HTTP Server TCP inbound on port $tcpPort" `
            -Direction Inbound `
            -Action Allow `
            -Protocol TCP `
            -LocalPort $tcpPort `
            -Enabled True `
            -Profile Domain,Private,Public `
            -ErrorAction Stop | Out-Null
        
        # TCP Outbound
        Write-Host "  - Adding TCP Outbound rule (port $tcpPort)..." -ForegroundColor Gray
        New-NetFirewallRule -DisplayName $ruleTcpOut `
            -Description "Allow $appName OTA HTTP Server TCP outbound on port $tcpPort" `
            -Direction Outbound `
            -Action Allow `
            -Protocol TCP `
            -RemotePort $tcpPort `
            -Enabled True `
            -Profile Domain,Private,Public `
            -ErrorAction Stop | Out-Null
        
        # UDP Inbound
        Write-Host "  - Adding UDP Inbound rule (port $udpPort)..." -ForegroundColor Gray
        New-NetFirewallRule -DisplayName $ruleUdpIn `
            -Description "Allow $appName UDP inbound on port $udpPort" `
            -Direction Inbound `
            -Action Allow `
            -Protocol UDP `
            -LocalPort $udpPort `
            -Enabled True `
            -Profile Domain,Private,Public `
            -ErrorAction Stop | Out-Null
        
        # UDP Outbound
        Write-Host "  - Adding UDP Outbound rule (port $udpPort)..." -ForegroundColor Gray
        New-NetFirewallRule -DisplayName $ruleUdpOut `
            -Description "Allow $appName UDP outbound on port $udpPort" `
            -Direction Outbound `
            -Action Allow `
            -Protocol UDP `
            -RemotePort $udpPort `
            -Enabled True `
            -Profile Domain,Private,Public `
            -ErrorAction Stop | Out-Null
        
        Write-Host "" -ForegroundColor Green
        Write-Host "SUCCESS: Firewall rules added successfully!" -ForegroundColor Green
        Write-Host "  TCP Port (OTA): $tcpPort" -ForegroundColor Green
        Write-Host "  UDP Port (Streaming): $udpPort" -ForegroundColor Green
        exit 0
    }
    catch {
        Write-Host "ERROR: Failed to add firewall rules" -ForegroundColor Red
        Write-Host "Details: $_" -ForegroundColor Red
        exit 1
    }
}
elseif ($Action -eq "remove") {
    Write-Host "Removing firewall rules for $appName..." -ForegroundColor Yellow
    
    try {
        Write-Host "  - Removing TCP Inbound rule..." -ForegroundColor Gray
        Remove-NetFirewallRule -DisplayName $ruleTcpIn -ErrorAction SilentlyContinue
        
        Write-Host "  - Removing TCP Outbound rule..." -ForegroundColor Gray
        Remove-NetFirewallRule -DisplayName $ruleTcpOut -ErrorAction SilentlyContinue
        
        Write-Host "  - Removing UDP Inbound rule..." -ForegroundColor Gray
        Remove-NetFirewallRule -DisplayName $ruleUdpIn -ErrorAction SilentlyContinue
        
        Write-Host "  - Removing UDP Outbound rule..." -ForegroundColor Gray
        Remove-NetFirewallRule -DisplayName $ruleUdpOut -ErrorAction SilentlyContinue
        
        Write-Host "" -ForegroundColor Green
        Write-Host "SUCCESS: Firewall rules removed successfully!" -ForegroundColor Green
        exit 0
    }
    catch {
        Write-Host "ERROR: Failed to remove firewall rules" -ForegroundColor Red
        Write-Host "Details: $_" -ForegroundColor Red
        exit 1
    }
}
else {
    Write-Host "Invalid action. Use 'add' or 'remove'." -ForegroundColor Red
    exit 1
}

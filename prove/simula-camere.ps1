# Simula le Mevo con ffmpeg: ogni "camera" manda un segnale di prova con audio
# al server Mevo Regia, come farebbe una Mevo con la diretta RTMP personalizzata.
# Uso:  powershell -File prove\simula-camere.ps1 [-Server 127.0.0.1] [-Camere 3]
param(
    [string]$Server = "127.0.0.1",
    [int]$Camere = 3,
    [string]$Ffmpeg = $env:MEVO_FFMPEG
)
if (-not $Ffmpeg) { $Ffmpeg = Join-Path $PSScriptRoot "..\..\tools\ffmpeg\bin\ffmpeg.exe" }
$font = "C\:/Windows/Fonts/arial.ttf"
$sorgenti = @("testsrc2=size=1280x720:rate=30", "smptehdbars=size=1280x720:rate=30", "testsrc=size=1280x720:rate=30")
$toni = @(440, 660, 880)
$processi = @()
for ($i = 1; $i -le $Camere; $i++) {
    $src = $sorgenti[($i - 1) % $sorgenti.Count]
    $tono = $toni[($i - 1) % $toni.Count]
    # Niente spazi negli argomenti: Start-Process di PowerShell 5 non li mette tra virgolette.
    $vf = "drawtext=fontfile='$font':text='MEVO_$i':fontsize=96:fontcolor=white:box=1:boxcolor=black@0.6:x=40:y=40"
    $argomenti = @(
        "-hide_banner", "-loglevel", "error", "-re",
        "-f", "lavfi", "-i", $src,
        "-f", "lavfi", "-i", "sine=frequency=$($tono):beep_factor=4:sample_rate=48000",
        "-vf", $vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "60", "-bf", "0", "-b:v", "3000k",
        "-c:a", "aac", "-b:a", "128k",
        "-f", "flv", "rtmp://$($Server):1935/live/cam$i"
    )
    $processi += Start-Process -FilePath $Ffmpeg -ArgumentList $argomenti -NoNewWindow -PassThru
    Write-Host "Camera simulata $i -> rtmp://$($Server):1935/live/cam$i (PID $($processi[-1].Id))"
}
Write-Host "Premi Ctrl+C per fermare."
try { Wait-Process -Id ($processi | ForEach-Object Id) } finally { $processi | Where-Object { -not $_.HasExited } | Stop-Process -Force }

param([switch]$Shortcut)
$ErrorActionPreference='Stop'
$homeDir=Join-Path $env:LOCALAPPDATA 'EdgeTunnel'
$sdk=Join-Path $homeDir 'sdk'
$oldExe=Join-Path $homeDir 'EdgeTunnel.exe'
$previousExe=Join-Path $homeDir '1.2\EdgeTunnel.exe'
$homeDir=Join-Path $homeDir '1.3'
New-Item -ItemType Directory -Force $homeDir | Out-Null
New-Item -ItemType Directory -Force $sdk | Out-Null
$archive=Join-Path $sdk 'webview.zip'
if(!(Test-Path $archive)){
    Invoke-WebRequest 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.4402.50/microsoft.web.webview2.1.0.4402.50.nupkg' -OutFile $archive
}
if((Get-FileHash $archive).Hash -ne 'CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B'){throw 'SDK mismatch'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip=[IO.Compression.ZipFile]::OpenRead($archive)
try{
    foreach($item in 'lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt'){
        $target=Join-Path $homeDir (Split-Path -Leaf $item)
        [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry($item),$target,$true)
    }
}finally{$zip.Dispose()}
$python=(Get-Command python.exe).Source
$exe=Join-Path $homeDir 'EdgeTunnel.exe'
$icon=Join-Path $homeDir 'EdgeTunnel.ico'
@'
import sys
from PIL import Image,ImageDraw
im=Image.new('RGBA',(256,256))
d=ImageDraw.Draw(im)
d.rounded_rectangle((4,4,252,252),64,'#0b1d39',outline='#3674b6',width=6)
for j,c in enumerate(('#4b8eff','#65e4ff','#ddfbff')):
    x=43+j*28
    d.arc((x,x,256-x,256-x),135,430,fill=c,width=16)
d.line((155,182,213,122),fill='#65e4ff',width=16)
im.save(sys.argv[1])
'@ | & $python -B - $icon
if($LASTEXITCODE){throw 'Icon generation failed'}
& "$env:windir\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /platform:x64 /codepage:65001 "/win32icon:$icon" "/out:$exe" "/r:$homeDir\Microsoft.Web.WebView2.Core.dll" "/r:$homeDir\Microsoft.Web.WebView2.WinForms.dll" "$PSScriptRoot\Desktop.cs"
if($LASTEXITCODE){throw 'Compilation failed'}
[IO.File]::WriteAllLines("$homeDir\paths.txt",@($python,$PSScriptRoot),[Text.Encoding]::UTF8)
$probe=Start-Process -FilePath $exe -ArgumentList '--check' -WindowStyle Hidden -PassThru -RedirectStandardError "$sdk/check.log"
if(!$probe.WaitForExit(30000) -or $probe.ExitCode -ne 0){throw 'Desktop verification failed'}
if($Shortcut){
    $path=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Edge Tunnel.lnk'
    $sc=(New-Object -ComObject WScript.Shell).CreateShortcut($path)
    if((Test-Path $path) -and $sc.TargetPath -notin @($exe,$oldExe,$previousExe)){throw 'Existing shortcut belongs to another application'}
    $sc.TargetPath=$exe
    $sc.WorkingDirectory=$homeDir
    $sc.IconLocation="$exe,0"
    $sc.Save()
}
Write-Output $exe

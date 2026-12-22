# Verifikasi EmberOS pada Windows

## Current policy checks

Use the [current native smoke checks](../verification.md#local-policy-smoke-checks). Start the backend under the signed-in user account. Use `python -B -m emberos.cli status` to check the authenticated API. See the [current quick start](../../README.md#quick-start) for per-user startup.

The sections below record the earlier prototype and its test procedure. The current per-user backend supersedes the earlier system-service and raw HTTP commands.

## Hasil dari laptop pengguna, paket 20261210

Windows, PowerShell 5.1, CPU-only. Pengguna menjalankan 20 tes Python (OK). Dengan .NET Framework 4.8 dan C# 5, desktop\launch.cmd membangun dan membuka WPF melalui csc.exe bawaan. Tidak ada .NET SDK yang terpasang atau diperlukan. Build dotnet terdahulu adalah pemeriksaan terpisah di Linux.

Di D:\TestEmber, Cancel mempertahankan isi awal. Confirm memindahkan 11 file ke Archives, Audio, Documents, Images, Spreadsheets, dan Presentations. PPTX masuk ke Presentations. Undo + yes mengembalikan semua 11 file dan menghapus semua folder kategori yang dibuat pada uji tersebut. Tampilan hitam-oranye, sudut bulat, gradasi, pesan “Restored: …”, serta pertanyaan “how much ram is avalaible” dilaporkan bekerja. Pengujian ini tidak membuktikan kelangsungan folder Images yang sudah dimiliki pengguna.

## Pemeriksaan revisi launcher di Linux

32 tes Python lulus pada Linux setelah tes timeout, interpreter, dan jalur shortcut ditambahkan (20 hasil terdahulu tetap tercatat terpisah). Tes baru mencakup: timeout tanpa listener = port bebas; timeout dengan listener = port sibuk; connection refused = port bebas; backend memakai env\python-embed\python.exe, bukan .venv; dan shortcut tidak lagi dimuat melalui pywin32 di embedded Python. Shortcut kini dikelola C# host melalui Windows Shell. C# host yang diperbarui pada revisi ini belum dikompilasi di lingkungan Linux saat ini karena csc, Mono, dan .NET SDK tidak tersedia. Jalankan perintah build di bawah pada Windows untuk memeriksa csc.exe bawaan; WPF dan Windows Shell juga perlu uji manual di Windows. Tidak ada SDK yang perlu dipasang di laptop untuk menjalankan prosedur berikut.

## Yang masih perlu diuji pada Windows

- Setup -CpuOnly -RebuildBitNet, batas 20 GB, installer lain yang aktif, perbaikan pip, serta penerapan patch static linking pada build Windows. Binary lama sudah bekerja sehingga rebuild dilewati.
- Uji manual folder Images yang dibuat sebelum pengelompokan. Tes otomatis terkait sudah ada.
- Pemilih folder, path panjang, minimize/maximize/restore dan indikator Thinking.
- Instalasi, penghapusan, koordinasi proses, error dialog dan penggunaan ikon baru. Seluruh pemeriksaan berikut merupakan prosedur uji, bukan laporan bahwa pengujian itu sudah lulus.

Gunakan PowerShell 5.1 dari folder proyek yang berisi setup.ps1. Jalankan setup dari PowerShell Administrator. Tutup GUI dan hentikan backend lama sebelum memperbarui. Jika backend berjalan di terminal, tekan Ctrl+C di terminal itu. Jika terpasang sebagai layanan, gunakan perintah berikut dari PowerShell Administrator.

~~~powershell
$svc = Get-Service EmberOSAgent -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') { Stop-Service EmberOSAgent -ErrorAction Stop }
~~~

Paket update hanya berisi file proyek lengkap yang berubah pada revisi ini. Ekstrak isinya ke folder proyek Windows yang sudah diuji. Folder env, bitnet, models, data dan konfigurasi lokal tidak ada di paket update. Paket source memuat seluruh source untuk instalasi baru. Tidak perlu pull atau push untuk menguji paket ini.

## 1. Periksa setup dan kompilasi BitNet

Jangan jalankan perintah berikut ketika llama-server dari sesi sebelumnya masih memakai binary di folder proyek. Jika hanya ingin memeriksa instalasi yang sudah bekerja, hilangkan opsi -RebuildBitNet. Biarkan internet aktif untuk mengunduh dependensi.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -CpuOnly -RebuildBitNet
if ($LASTEXITCODE -ne 0) { throw 'Setup gagal. Periksa pesan kegagalan sebelum melanjutkan.' }
$py = '.\env\python-embed\python.exe'
& $py -m pip --version
& $py -m pip check
& $py -c "import setuptools, psutil, pydantic, rich, pybase64, poetry.core, sentence_transformers, win32serviceutil"
Get-Item .\bitnet\llama-server.exe
& .\bitnet\llama-server.exe --version
Select-String -Path .\bitnet\src\build\CMakeCache.txt -Pattern '^BUILD_SHARED_LIBS:[^=]+=OFF$'
Get-Service EmberOSAgent
~~~

Periksa juga komponen VS. Hasil harus memuat satu instance lengkap dengan isComplete bernilai True.

~~~powershell
$vw = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$parts = @('Microsoft.VisualStudio.Component.VC.Tools.x86.x64','Microsoft.VisualStudio.Component.VC.Llvm.Clang','Microsoft.VisualStudio.Component.VC.Llvm.ClangToolset','Microsoft.VisualStudio.Component.VC.CMake.Project','Microsoft.VisualStudio.Component.Windows11SDK.22621')
(& $vw -products '*' -version '[17.0,18.0)' -requires @parts -format json | Out-String | ConvertFrom-Json) | Select-Object installationPath,isComplete,isLaunchable
~~~

Ulangi setup tanpa -RebuildBitNet untuk memastikan instalasi yang sudah ada dapat digunakan kembali. Pemeriksaan 20 GB dan installer lain hanya dijalankan jika komponen VS benar-benar perlu diinstal. Untuk menguji kegagalan tersebut, gunakan VM atau mesin uji yang belum memiliki toolset lengkap. Buka VS Installer lalu jalankan setup. Seharusnya setup berhenti sebelum memulai installer kedua. Jangan penuhi disk atau merusak pip di laptop utama demi memancing kegagalan. Pada salinan environment uji dengan pip yang memang rusak, setup harus memperbaiki pip atau keluar dengan kode bukan nol. Pesan selesai hanya boleh muncul setelah verifikasi akhir berhasil.

## 2. Jalankan tes dan klien

~~~powershell
& $py -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw 'Tes gagal.' }
& .\desktop\launch.cmd /build-only
if ($LASTEXITCODE -ne 0) { throw 'Build csc.exe gagal.' }
Start-Service EmberOSAgent
& .\build\desktop\EmberOS-Chat.exe
~~~

Jika biasanya memakai backend standalone, jalankan perintah berikut di terminal kedua dari folder proyek sebagai pengganti Start-Service. Gunakan satu backend saja. Cara ini juga memakai akun Windows yang sama dengan File Explorer untuk resolusi Downloads.

~~~powershell
.\env\python-embed\python.exe -m emberos.service
~~~

## 3. Uji alur file tanpa menyentuh dokumen pribadi

Buat folder uji baru dengan beberapa file contoh. Perintah ini menampilkan prompt yang dapat langsung disalin ke chat. Folder Images sengaja dibuat lebih awal.

~~~powershell
$demo = Join-Path $env:TEMP ('Ember QA ' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $demo,(Join-Path $demo 'Images') | Out-Null
'deck.pptx','picture.png','notes.txt' | ForEach-Object { Set-Content -LiteralPath (Join-Path $demo $_) -Value 'sample' }
'Could you sort the files in "{0}" by type?' -f $demo
~~~

- Kirim prompt. Tidak ada file yang boleh berpindah sebelum persetujuan. Pilih Cancel dan periksa di Explorer.
- Kirim kembali. Pastikan deck.pptx menuju Presentations. Pilih Confirm. Tambahkan satu file contoh baru secara manual ke Documents.
- Kirim undo lalu yes. Ketiga file sumber kembali. Presentations hilang jika kosong. Images tetap ada karena sudah ada sebelumnya. Documents dan file tambahan tetap ada.
- Kirim “relocate these files somewhere”. Agen harus meminta folder atau instruksi lebih jelas. Coba “How much RAM is available?” untuk memastikan chat biasa masih bekerja.
- Untuk Downloads yang dialihkan, bandingkan lokasi pada preview dengan lokasi Downloads di Explorer, lalu pilih Cancel. Known Folder mengikuti akun proses backend. Bila layanan menggunakan akun lain, gunakan pemilih folder untuk mengirim path milik pengguna secara eksplisit.
- Periksa visual WPF sesuai checklist di desktop/README.md.

## 4. Pemeriksaan khusus setup

Perintah di bagian 1 menguji build positif. Periksa juga bahwa sumber dan cache sama-sama memakai static linking.

~~~powershell
Select-String .\bitnet\src\setup_env.py -SimpleMatch '-DBUILD_SHARED_LIBS=OFF'
Select-String .\bitnet\src\build\CMakeCache.txt '^BUILD_SHARED_LIBS:[^=]+=OFF$'
~~~

Untuk dua cabang preflight, gunakan VM Windows sekali pakai dengan toolset VS belum lengkap, Git tersedia, dan PowerShell Administrator. Jalankan dari root proyek. Pada VM yang disk sistemnya memang tersisa kurang dari 20 GB, tutup VS Installer dan jalankan blok berikut. Harapkan pesan ruang tidak cukup dan exit bukan nol. Jangan isi disk laptop utama. Kemudian pada VM dengan ruang cukup, buka Visual Studio Installer dan biarkan terbuka. Jalankan blok yang sama. Harapkan pesan tentang installer lain, tanpa memulai instalasi kedua.

~~~powershell
Get-PSDrive -Name ($env:SystemDrive.TrimEnd(':')) | Select-Object Name,Free
Get-Process vs_installer,vs_installershell,vs_buildtools -ErrorAction SilentlyContinue
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -CpuOnly -RebuildBitNet -SkipShortcuts
"Exit code = $LASTEXITCODE"
~~~

Untuk memeriksa perbaikan pip secara nyata, gunakan hanya snapshot VM uji dengan environment embedded yang sudah terpasang dan internet aktif. Dari folder proyek salinan, jalankan blok berikut. Direktori asli dipindah dengan nama baru agar kerusakan simulasi dapat diperiksa. Kembalikan snapshot VM setelah pengujian. Jangan jalankan simulasi ini di instalasi harian.

~~~powershell
$py = '.\env\python-embed\python.exe'
$pipDir = '.\env\python-embed\Lib\site-packages\pip'
Rename-Item -LiteralPath $pipDir -NewName 'pip.saved-for-qa' -ErrorAction Stop
& $py -m pip --version
if ($LASTEXITCODE -eq 0) { throw 'Fixture gagal. pip masih berfungsi sebelum repair.' }
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -CpuOnly -SkipShortcuts
if ($LASTEXITCODE -ne 0) { throw 'Setup tidak memulihkan environment uji. Baca error.' }
& $py -m pip --version
& $py -m pip check
~~~

## 5. Uji manual folder dan tampilan

Setelah Undo pada bagian 3, periksa hasil persisnya di PowerShell yang sama. Images harus ada meskipun kosong.

~~~powershell
Test-Path -LiteralPath (Join-Path $demo 'Images') -PathType Container
Test-Path -LiteralPath (Join-Path $demo 'Presentations')
Get-ChildItem -LiteralPath $demo -File | Select-Object Name
~~~

Harapkan True, False, kemudian deck.pptx, notes.txt, picture.png. Untuk uji pembungkusan teks pada WPF, buat path yang panjang namun masih di bawah batas path tradisional Windows.

~~~powershell
$long = Join-Path $demo ('folder with spaces ' + ('a' * 38))
New-Item -ItemType Directory -Path $long -Force | Out-Null
Set-Content -LiteralPath (Join-Path $long (('p' * 56) + '.pptx')) -Value 'sample'
$long
~~~

Pilih Choose folder, uji Up, masukkan path tadi dan pilih Open, lalu Use this folder. Cek kedua ujung path pada pratinjau, persempit jendela dan periksa pembungkusan. Cancel harus tidak memindah file. Coba pemilih folder sekali lagi lalu batalkan dialognya. Klik minimize, pulihkan dari taskbar, maximize, restore lalu cek ukuran dan posisi. Kirim “How much RAM is available?”. Untuk melihat Thinking pada permintaan yang lebih lama, kirim “Tell me a short story about a cat”. Harapkan indikator berdenyut ketika menunggu dan kembali Ready setelah jawaban. Jangan anggap animasi yang terlalu cepat untuk terlihat sebagai bukti gagal.

## 6. Uji ikon baru tanpa mengulang setup

1. Tutup chat. Ekstrak update ke root proyek yang sama. Dari Explorer, klik dua kali **desktop\install-shortcuts.cmd** sebagai pengguna biasa. Di Command Prompt, perintah setaranya berikut. Jendela build sekali saat instalasi itu normal. Menjalankan ikon sehari-hari tidak memerlukan terminal. Tidak perlu menjalankan setup penuh.

~~~bat
desktop\install-shortcuts.cmd
~~~

2. Pastikan Desktop dan Start menampilkan EmberOS dengan ikon hitam-oranye. Periksa target keduanya dari PowerShell biasa bila diperlukan.

~~~powershell
$wsh = New-Object -ComObject WScript.Shell
$links = @('DesktopDirectory','Programs') | ForEach-Object { Join-Path ([Environment]::GetFolderPath($_)) 'EmberOS.lnk' }
$links | ForEach-Object { $link = $wsh.CreateShortcut($_); [pscustomobject]@{Exists=(Test-Path -LiteralPath $_); Target=$link.TargetPath; Icon=$link.IconLocation} }
$port = (Get-Content .\config\default.json -Raw | ConvertFrom-Json).agent_api_port
~~~

3. **Mulai tanpa backend.** Gunakan sesi baru dengan layanan stopped dan tanpa standalone. Hentikan hanya backend demo yang kamu kenali sebelum memulai uji. Klik dua kali EmberOS di Desktop, lalu segera klik ikon Start. Harapkan satu chat setelah API siap, tanpa konsol, UAC atau backend kedua. Setelah masuk, jalankan blok ini. Simpan PID dan pastikan prompt RAM mengembalikan nilai nyata.

~~~powershell
$status = Invoke-RestMethod "http://127.0.0.1:$port/status"
$status | Select-Object service,runtime_server,server_port
$first = (Get-NetTCPConnection -LocalPort $port -State Listen | Select-Object -First 1).OwningProcess
Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'python.exe','pythonw.exe' -and $_.CommandLine -match '-m\s+emberos\.service' } | Select-Object ProcessId,CommandLine
Get-Content "$env:LOCALAPPDATA\EmberOS\logs\launcher.log" -Tail 20
~~~

Periksa log memuat `Launcher starting with interpreter ...env\python-embed\python.exe`, status probe pertama, serta `Starting backend with interpreter ...env\python-embed\python.exe` jika launcher membuat backend. Tidak boleh ada path `.venv`. Jika chat tidak terbuka atau input tidak bisa diketik, jangan klik ikon berkali-kali. Jalankan perintah log berikut dan simpan hasilnya; urutan pesan akan menunjukkan apakah gagal sebelum pengecekan API, saat memulai backend, atau ketika membuka WPF.

~~~powershell
Get-Content "$env:LOCALAPPDATA\EmberOS\logs\launcher.log" -Tail 40
Get-Content "$env:LOCALAPPDATA\EmberOS\logs\backend-startup.log" -Tail 40 -ErrorAction SilentlyContinue
Get-Process EmberOS,EmberOS-Chat,python,pythonw -ErrorAction SilentlyContinue | Select-Object ProcessName,Id,Path
~~~

4. **Tutup dan buka lagi.** Setelah chat ditutup, GET /status tetap bekerja. Buka dari Start. PID listener yang sama berarti backend digunakan kembali. Pada sesi terpisah dengan layanan EmberOSAgent yang sudah berjalan dan API sehat, ulangi uji ini. Tidak boleh ada proses standalone baru. Layanan tetap hidup saat chat ditutup. Jangan mulai layanan dan standalone manual secara bersamaan karena launcher lama/layanan tidak memakai kunci milik ikon.

~~~powershell
(Invoke-RestMethod "http://127.0.0.1:$port/status").service
(Get-NetTCPConnection -LocalPort $port -State Listen | Select-Object -First 1).OwningProcess -eq $first
Get-Service EmberOSAgent -ErrorAction SilentlyContinue
~~~

5. **Uji dialog error tanpa merusak environment.** Tutup semua chat. Blok berikut menyembunyikan sementara EXE klien di folder build. Jalankan, baca dan tutup dialog, lalu file dikembalikan. Periksa pesan dan path log.

~~~powershell
$chat = (Resolve-Path .\build\desktop\EmberOS-Chat.exe).Path
$hold = $chat + '.qa-hold'
[IO.File]::Move($chat,$hold)
try { Start-Process .\build\desktop\EmberOS.exe -Wait } finally { [IO.File]::Move($hold,$chat) }
Get-Content "$env:LOCALAPPDATA\EmberOS\logs\launcher.log" -Tail 8
~~~

6. **Hapus shortcut.** Klik dua kali **desktop\remove-shortcuts.cmd**, atau jalankan perintah di bawah. Kedua link harus hilang. Model, data, konfigurasi dan backend yang sedang berjalan tetap ada. Install kembali bila ingin memakai ikon.

~~~powershell
.\desktop\remove-shortcuts.cmd
$links | ForEach-Object { Test-Path -LiteralPath $_ }
~~~

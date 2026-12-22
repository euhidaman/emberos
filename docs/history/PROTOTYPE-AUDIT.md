# EmberOS-Windows — audit prototipe, 11 Desember 2026

Basis audit adalah checkout lokal cabang prototipe Windows, pengujian pengguna atas paket 20261210, sepuluh bagian Local_Agentic_Operating_Layer_Visual_Guide.docx beserta delapan ilustrasinya, dan pesan mentor yang dibagikan di chat. Ilustrasi pada dokumen adalah rancangan. Belum ada rekaman pengukuran latensi atau video demo pembanding yang dapat diuji di sini. Audit ini tidak mengubah backend, routing, kebijakan, atau desain chat.

## Dari pesan ke tindakan

1. WPF **EmberChat.Query** di desktop/Chat.cs mengirim input ke POST /query pada loopback. **AgentAPIHandler._handle_query** di emberos/service.py memanggil **EmberAgent.run_once**, yang mengambil lock lalu memanggil **_process** di emberos/agent.py.
2. **_process** menyelesaikan **pending_clarification** terlebih dahulu, lalu **_check_confirmation**. Yes menjalankan **_execute_confirmed** pada data tersimpan. No membatalkan. Pesan lain dapat menghapus persetujuan tertunda dan diproses sebagai permintaan baru.
3. **_route_special_intents** mencoba **organize_request** (emberos/file_intent.py), lalu berbagai handler deterministik, termasuk **_handle_system_query**, pencarian, daftar file, Undo dan tugas. Sebagian handler yang sudah terpilih masih dapat meminta bantuan BitNet untuk isinya. Contohnya pengelompokan konten dan ringkasan dokumen.
4. Untuk pengelompokan berdasarkan tipe, **_preview_organize → organize_folder_by_type → _plan_groups** membentuk daftar sumber dan tujuan. Agen menyimpan daftar itu pada pending_confirmation. Setelah yes, **execute_move_plan** di use_cases/file_ops.py memvalidasi dan menjalankan daftar tersebut. Tombol Confirm dan Cancel mengirim yes dan no melalui endpoint yang sama.
5. Jika aturan awal tidak menjawab, **looks_like_file_action** memeriksa apakah ini permintaan file. Untuk permintaan lain, **_route_via_manifest → emberos/router.py:route → LLMClient.chat** meminta BitNet memilih nama handler dari daftar. Router memvalidasi nama. Ia juga mengenal rangkaian nama dengan tanda panah dan berhenti ketika perlu konfirmasi. Tidak ada model planner kedua pada tahap ini.
6. Setelah itu ada aturan cadangan, termasuk pertanyaan lanjutan tentang dokumen. Permintaan file yang dikenali tetapi tidak bisa ditangani menghasilkan **FILE_HELP**. Pesan lain yang masih belum terjawab masuk ke **ContextWindowManager.get_messages_for_llm → LLMClient.chat**. Model dapat memberi teks atau JSON tool. Untuk JSON normal, **_check_destructive** memeriksa sebagian operasi, **_execute_tools_with_interrupt** memakai **ToolRegistry.execute_tool**, dan model bisa merangkum hasil. Ada jalur pemulihan JSON cacat yang dapat memanggil tool dengan parameter kosong. Pemeriksaan ini belum merupakan gerbang izin menyeluruh.

## Model yang benar-benar dirujuk Windows

| Komponen | Peran | Bukti |
|---|---|---|
| BitNet b1.58 2B-4T GGUF | Inferensi teks lokal lewat llama-server. Model yang sama dipakai untuk pemilihan handler bila diperlukan, chat, serta tugas tertentu seperti ringkasan dan pengelompokan konten. CPU-only sudah dilaporkan bekerja pada laptop. | scripts/download_model.py, config/default.json, emberos/bitnet_manager.py (start_server), emberos/agent.py (start dan _warmup_llm), emberos/llm_client.py |
| all-MiniLM-L6-v2 | Membuat vektor untuk pencarian kemiripan percakapan di Chroma. Tidak menghasilkan jawaban chat atau memilih operasi. | emberos/memory.py, VectorStore.__init__, add, search. Identitas model dari source. Tidak ada trace pemuatan per-model dari laptop. |
| Komponen lain | Python/psutil membaca RAM dan proses, SQLite menyimpan percakapan, Python mengelola file. Tidak ditemukan pemuatan model ketiga, model visi, Needle, SmolLM2, model pembanding lain, atau runner evaluasi eksternal di jalur runtime Windows yang diperiksa. | emberos/context.py, emberos/tools.py, use_cases/system_queries.py, emberos/agent.py dan config. Paket transformers yang terpasang sendiri tidak membuktikan model lain dimuat. |

## Mengapa percakapan terasa kaku

Nilai RAM adalah pengukuran asli dengan kalimat format tetap dari get_ram_status. Daftar folder, pratinjau, konfirmasi, laporan pindah dan Restored juga dibuat oleh kode. Jawaban generatif tersedia pada jalur lain. Mengubah gaya bahasa model saja tidak akan mengubah pesan dari handler ini. Pratinjau yang deterministik membantu menjaga persetujuan tetap akurat.

| Masukan | Hasil yang dapat ditelusuri |
|---|---|
| how much ram is avalaible | Bekerja di Windows. Frasa “how much ram” sudah cocok tanpa harus mengenali kata yang salah ketik. |
| Could you sort the files in "D:\TestEmber" by type? | Parser menerima permintaan sopan dan path dengan posisi ini. Meminta pratinjau. Pola sejenis diuji otomatis, dan frasa dasar dengan path Windows telah berhasil di laptop. |
| group files in my Downloads | Tidak perlu mengetik path absolut. Windows Known Folder mengikuti akun backend. Pengujian path Downloads yang dialihkan memakai mock. Jika layanan berjalan sebagai akun lain, picker memberikan path pengguna secara eksplisit. |
| list files in that folder | Pada uji fungsi dengan last_dir berisi folder uji, daftar isinya muncul. _handle_list_dir memakai _resolve_folder_from_text. |
| organize that folder by type | Dengan last_dir yang sama, parser organisasi tetap meminta folder. Ia tidak mencari last_dir pada jalur ini. |
| organize the files I just moved | Meminta folder lagi. Jurnal mendukung Undo operasi, tetapi hasil move tidak otomatis menjadi kumpulan file bernama “the files I just moved”. |
| sort files by project deadline | Menolak pengelompokan yang tak didukung dengan petunjuk aman. Tidak berpindah ke LLM. |

Tiga contoh terakhir dan contoh listing diuji langsung pada fungsi router di Linux dengan folder sementara dan pemanggilan manifest dinonaktifkan. Tidak ada file pengguna dipindahkan. Konteks terbatas pada handler tertentu. _ctx menyimpan last_dir, last_files, dan teks dokumen terakhir. Sebagian pencarian dan operasi lanjutan memakai hasil tersebut. Riwayat percakapan dan pencarian vektor tidak menjamin setiap rujukan bahasa alami terikat ke objek yang benar.

## Posisi fine-tune SmolLM2

Workspace eksperimen terpisah memiliki skrip pelatihan intent, planner, router, dan artefak GGUF hasil pelatihan. Model dasarnya juga tersedia di workspace tersebut. Paket Windows tidak memuat artefak terlatih atau mengimpor planner tersebut. Menyalin GGUF atau mengganti nama model BitNet saja tidak cukup.

Pada saat audit, usulan tindak lanjut mencakup runner CPU Windows yang kompatibel dengan GGUF SmolLM2 dan template pelatihannya. Usulan tersebut mencakup pemanggilan planner pada permintaan ambigu, validasi keluaran plan/clarify/no_action/unsupported dan dependensi langkah, lalu pemetaan worker ke handler Windows yang diizinkan. Pemeriksaan scope, pratinjau, persetujuan dan Undo tetap menjadi syarat dalam kode tepercaya. Usulan pengujian mencakup pengukuran akurasi terhadap aturan saat ini, penolakan yang tepat, waktu respons dan RAM di laptop sebelum menjadikannya default. Tidak ada integrasi yang dilakukan pada ronde ini.

## Perbandingan dengan panduan mentor

Met menandai persyaratan sempit yang didukung bukti. Partial berarti sebagian tersedia. Not met menandai kontrak yang tidak diimplementasikan atau bertentangan dengan kode. Cannot verify menandai hasil yang memerlukan pengukuran atau bukti tambahan. Item lanjutan tidak dianggap syarat demo saat ini.

| Persyaratan | Status | Bukti | Yang masih kurang |
|---|---|---|---|
| Aplikasi Windows terpisah dari browser, berjalan di laptop CPU-only | met | Pengguna membuka WPF melalui desktop/launch.cmd, menjalankan RAM dan alur 11 file di laptop CPU-only | Berlaku untuk perangkat dan build yang diuji |
| Respons terasa langsung; sesuai video contoh mentor | cannot verify | Tampilan disetujui pengguna; DOCX menyebut target performa belum diukur | Video tidak tersedia sebagai artefak pembanding yang dapat diperiksa; ukur waktu respons dingin/hangat termasuk persentil |
| Kerja di repo yang sama pada branch terpisah; review mentor sebelum merge | partial | Remote euhidaman/EmberOS-Windows, cabang lokal prototipe Windows | Perubahan belum dipush; belum ada bukti PR/review/merge atau presentasi |
| Aturan untuk kasus murah, model keputusan kecil opsional, keputusan terpisah dari eksekusi | partial | _route_special_intents, router.route, ToolRegistry | BitNet memilih sebagian handler; tidak ada evaluasi model pembanding atau perbandingan dengan aturan dan abstention |
| Prioritas rendah, 1–2 thread awal, model dimuat sesuai perlu, jeda saat CPU/RAM tertekan, watcher folder dengan rescan bila overflow | not met | setup.ps1 memakai jumlah logical processor; agent.start melakukan warm-up; SystemContextMonitor melakukan polling | Tidak ditemukan rangkaian pembatasan, unload saat idle, dan watcher tersebut |
| Core idle di bawah 150 MB, benchmark 8 GB/16 GB, tetap responsif saat kerja biasa | cannot verify | Pengujian CPU laptop tersedia; tidak ada pengukuran working set core yang memisahkan worker inferensi | Profil RAM, CPU, puncak, latensi, cold/warm, dan kedua kelas perangkat |
| Privasi offline setelah instalasi | cannot verify | Endpoint model loopback dan Chroma lokal; unduhan dependensi/model saat setup | Uji cold start dengan cache lengkap dan jaringan mati, verifikasi telemetry serta koneksi keluar |
| Tidak ada arbitrary shell, terminasi paksa atau perubahan sistem di rilis pertama | not met | emberos/tools.py mendaftarkan run_shell dan kill_process; emberos/agent.py memiliki handler daya/pengaturan | Blok di level kebijakan/tool, batas hak akses, dan uji negatif. Jangan demonstrasikan kemampuan ini pada data penting |
| Client/worker standard-user, IPC lokal terautentikasi, scope baca opt-in, deny writes by default | partial | WPF, worker Python, registry dan user shortcut tersedia. emberos/service.py memakai HTTP loopback; context.py membaca clipboard/window | Named pipe/otentikasi belum ada. Belum ada scope baca dan identitas yang ditegakkan menyeluruh. Akun service dapat berbeda |
| Preview, persetujuan sekali pakai, target tepat, validasi ulang | partial | pending_confirmation, _validate_move, execute_move_plan; Cancel/Confirm 11 file di Windows | Sudah bekerja untuk pengelompokan. Belum ada policy engine universal, plan hash, expiry, binding identitas pengguna/handle, serta pengecualian root terlindungi di seluruh adapter |
| Cari file dan baca isi dokumen pada scope yang disetujui | partial | find_files di use_cases/file_ops.py; parser di use_cases/file_analysis.py; _group_docs_by_llm membaca cuplikan | Belum ada indeks FTS5 yang dibatasi izin, parser worker terisolasi, skip/review konsisten untuk file terkunci/terenkripsi dan proteksi prompt dari isi dokumen. OCR opsional |
| Kategori yang disetujui, alasan/ambiguity, tujuan pilihan pengguna, estimasi ruang, virtual tags | partial | smart_organize_folder memberi usulan berdasarkan cuplikan; WPF menampilkan sumber dan tujuan | Belum ada semua kontrol tersebut. Demo PPTX membuktikan klasifikasi ekstensi saja |
| Pindah file berdasarkan tipe yang ditampilkan, Cancel tanpa perubahan, Undo batch | met | Windows: 11 file; PPTX ke Presentations; semua kembali dan folder kategori buatan hilang. Tes konflik dan pembatalan | Folder Images yang dibuat *sebelum* operasi masih perlu uji manual spesifik |
| Semua write aman, tidak menimpa atau menghapus permanen, history dan Undo per-file/batch | partial | SnapshotManager dan tes konflik, backup hash serta version check untuk operasi tertentu | Belum universal untuk setiap tool/metadata/volume; belum ada history terpadu. Uji Windows untuk kondisi konflik lain diperlukan |
| Pisahkan knowledge, jurnal SQLite durable, dan vault terenkripsi per-user | partial | SQLite percakapan + Chroma; data/backups berisi byte asli dan meta.json. _save memakai fsync dan replace | Bukan journal.db dengan WAL/FULL dan SQLite Online Backup. Belum ada tata letak vault per-user, DPAPI, ACL, audit log sensitif, kuota serta bukti pemulihan seluruh metadata Windows |
| Prepare/execute/verify/compensate/reconcile, hentikan writes setelah crash, pertahankan perubahan pengguna | partial | snapshot_file, commit, peek_last_batch, rollback_by_id; tes restart setelah move dan tes konflik | Belum ada protokol semua adapter, startup write barrier, reservasi kapasitas dan pengujian putus daya di tiap fase |
| Level recovery file/job, kuota, retensi 30 hari yang disarankan, backup independen | partial | Undo file/job dan retensi default tujuh hari pada config/snapshot | Belum ada kuota yang ditunjukkan atau backup off-device. VSS/System Restore/privilege broker adalah rencana lanjutan, bukan kemampuan demo |
| Pantau RAM/proses, diagnosis pressure, ranking aman, close normal per-app, serahkan save dialog, ukur ulang | partial | get_ram_status / get_running_processes. RAM teruji di laptop | Belum ada alur commit/page faults, pengecualian proses penting, UI Automation normal-close plus persetujuan, pemeriksaan save dan pengukuran pascatindakan. Kill process bukan pengganti |
| Tray dengan status, approval, riwayat, Undo dan emergency pause | partial | emberos/tray.py membuka chat/status/log/restart/exit; WPF punya approval dan Undo | Belum ada seluruh kontrol dalam tray dan bukti pause menyeluruh |
| Uji release untuk file terkunci, low disk, expiry, collision, konten berbahaya, vault hilang, rollback conflict, offline dan kegagalan tiap fase | partial | Tes file/Undo/routing dan catatan Windows. Ada tes untuk sebagian perubahan sumber/tujuan serta konflik | Matriks kegagalan lengkap dan bukti Windows belum tersedia. Skenario installer pada WINDOWS-VERIFY.md masih prosedur, belum hasil |

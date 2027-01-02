# Rencana: PBJT 10% untuk Dine In (khusus pos.sarimaya.id)

Status: rencana, belum ada perubahan di server. Semua fakta di bawah dibaca dari pos.sarimaya.id dan repo `custom_erp`.
`erp.sarimaya.id` tidak termasuk.

## 0. Kondisi sekarang (fakta)

| Hal | Temuan |
|---|---|
| Template pajak | `Sales Tax - IBS` = PPN 11% On Net Total ke akun `PPN Keluaran - IBS`. Tidak dipakai di POS Profile mana pun. |
| POS Profile | Ciwaringin, Dramaga, Merdeka, Sukahati. Kolom `taxes_and_charges` kosong di semuanya. |
| Channel | Diambil dari `POS Invoice.custom_order_source`: Dine In, Takeaway, GoFood, GrabFood, ShopeeFood (`setup/pos_hooks.py` CHANNEL_MAP). QR meja juga membuat invoice `Dine In` (`api/qr_order.py`). |
| Pajak yang ada | Hanya baris "Ongkos Kirim" (Actual) dari hook `sync_shipping_fee_charge`. |
| Omzet di laporan | `SUM(grand_total)` (`api/owner.py` `_query_period_sales`, 39 kemunculan di owner.py, 12 di owner_export.py). Setelah ada pajak, angka ini ikut memuat PBJT. |
| Item Tax Template | Tidak ada yang terpasang di Item. |
| Company | `tax_id` kosong. |
| Ciwaringin | 559 POS Invoice submitted (1–26 Des 2026, Rp104,9 jt = 99,8% seluruh omzet), 1 draft, 1 Opening Entry masih Open, user `c-kasir@sarimaya.id`. |
| Cabang lain | Merdeka 3 invoice, Dramaga dan Sukahati 0 invoice. |

## 1. Perubahan di NextERP (data/konfigurasi)

1. **Akun baru** (Liability, tipe Tax) di bawah `Duties and Taxes - IBS`: `Utang PBJT Restoran - IBS`.
   PBJT adalah pajak daerah, bukan PPN. Jangan dipakai akun `PPN Keluaran`.
2. **Template pajak**: `PBJT Dine In 10% - IBS` (Sales Taxes and Charges Template).
   - Baris: On Net Total, rate 10, akun `Utang PBJT Restoran - IBS`, deskripsi "PBJT Restoran (10%)".
   - `included_in_print_rate = 0` (PBJT ditambahkan di atas harga menu, dibebankan ke customer).
   - Bukan default template. Template PPN lama dibiarkan, tidak dipakai.
3. **Custom field baru** (fixtures `custom_field.json`):
   - `POS Profile.custom_pbjt_template` (Link ke template). Kosong = cabang tanpa pajak. Tarif bisa beda per cabang bila Perda kota berbeda.
   - `POS Invoice.custom_pbjt_amount` (Currency, read only). Ringkasan cepat untuk laporan dan struk.
   - Company: isi `tax_id` dengan NPWPD/NPWP usaha (dibutuhkan untuk struk).
4. **POS Profile.taxes_and_charges tetap kosong.** Alasan: POS bawaan ERPNext memasang pajak POS Profile ke semua invoice, padahal pajak hanya untuk Dine In. Pajak dipasang oleh hook (bagian 2).
5. Tidak dipakai: Item Tax Template (semua menu kena), Tax Rule, Tax Category.
6. Setup dibuat lewat patch idempotent di `custom_erp/setup/seed.py` (pola sama dengan `ensure_shipping_fee_account`), dijalankan `bench migrate` sekali di site pos saja.

## 2. Aturan hitung (server, satu-satunya sumber kebenaran)

Hook baru `sync_pbjt_charge(doc)` di `setup/pos_hooks.py`, dipanggil dari `POS Invoice.before_validate` setelah `sync_channel_price_list_and_override`:

- `custom_order_source == "Dine In"`, bukan return, dan POS Profile punya `custom_pbjt_template` → pasang/ganti baris pajak dari template, isi `taxes_and_charges`.
- Selain itu → buang baris PBJT (mencegah sisa saat channel diganti).
- Dasar pajak = Net Total setelah diskon. Ongkos kirim tidak kena (Dine In tidak punya ongkir).
- Retur (`is_return`): baris pajak mengikuti invoice asal (nilai negatif), tidak dihitung ulang dari template.
- Pembulatan: IDR presisi 0. Tarif 10% dari harga kelipatan 500 hampir selalu bulat. Yang berdiskon bisa pecahan, biarkan ERPNext membulatkan tax_amount, dan uji kasusnya.
- Tanggal mulai (opsional): `POS Profile.custom_pbjt_start_date`, supaya draf lama tidak berubah saat dibuka ulang.
- Hook Python yang sama melindungi semua jalur: aplikasi POS, QR meja, input manual di desk.

Pertanyaan yang harus dijawab client sebelum kode:
- Harga menu sudah termasuk pajak atau ditambah di atas? Rencana ini memakai ditambah di atas. Kalau sudah termasuk, cukup set `included_in_print_rate = 1`, total ke customer tidak berubah.
- Tarif kota masing-masing cabang. "Maksimal 10%" adalah batas UU HKPD (UU 1/2022); tarif pasti ditetapkan Perda. [INFERENCE] Ada batas omzet pengecualian yang diatur Perda; periksa apakah usaha masuk.

## 3. POS: cabang dan Ciwaringin

- **Yang didukung:** Merdeka, Dramaga, Sukahati. Isi `custom_pbjt_template` di ketiganya.
- **Hapus POS Ciwaringin: tidak bisa benar-benar dihapus.** Frappe menolak menghapus dokumen yang dipakai 560 POS Invoice, Opening Entry, Branch Cash Mutation, dan lainnya. Menghapus paksa merusak GL/laporan.
- **Yang dilakukan (soft remove):**
  1. Tutup Opening Entry Ciwaringin yang masih Open lewat POS Closing Entry, selesaikan 1 draft invoice (Rp50.000) jadi submit atau hapus.
  2. Lepas `c-kasir@sarimaya.id` dari POS Profile User, nonaktifkan user kasirnya.
  3. Set `POS - Ciwaringin.disabled = 1`. Warehouse `WH - Ciwaringin - IBS` tidak diubah.
- **Perubahan kode agar stok Ciwaringin tetap tampil:** halaman Bahan Baku & Stok memetakan cabang ke gudang lewat POS Profile yang enabled (`_resolve_branch`, `wh_to_branch` di `api/owner.py`, daftar `BRANCHES` di owner dan kasir). Setelah profile dinonaktifkan, gudang Ciwaringin hilang dari halaman stok. Solusi: custom field `POS Profile.custom_is_production` (centang) dan daftar cabang stok = profile enabled + profile `custom_is_production`. Laporan penjualan, kas, dan aplikasi POS mengabaikan profile yang disabled.
- **Keputusan yang perlu dari kamu:** 559 invoice Desember itu tampak seperti data percobaan atau impor. Kalau mau dibuang dari laporan, itu pekerjaan terpisah (cancel + hapus, ada GL Entry) dan harus ada backup dulu. Rencana ini tidak menyentuhnya.

## 4. Owner API dan laporan

Definisi baru (berlaku di owner.py dan owner_export.py):
- **PBJT** = jumlah `tabSales Taxes and Charges.tax_amount` dengan `account_head` = akun PBJT, per invoice submitted.
- **Omzet** = `grand_total − PBJT` (ongkir tetap terhitung seperti sekarang, jadi angka historis tidak berubah).
- **Total Bayar** = `grand_total`.

Perubahan:
1. `_query_period_sales` dan turunannya (KPI, pertumbuhan, AOV, kanal, cabang): ganti `SUM(grand_total)` menjadi omzet di atas, tambah `total_pbjt`. Harus diuji pada semua 39 kemunculan di `owner.py`.
2. Riwayat Transaksi: tambah kolom PBJT, dialog detail menampilkan Subtotal, Diskon, PBJT 10%, Ongkir, Total (memakai `pay-summary` yang sudah ada).
3. Ringkasan: kartu baru "PBJT Terutang" (periode, per cabang).
4. Export Excel/PDF: kolom PBJT di Ringkasan dan Transaksi; halaman cetak Bahan Baku tidak terpengaruh.
5. Laporan PBJT bulanan per cabang (dasar SPTPD): DPP (Dine In net), PBJT, jumlah transaksi. Rekonsiliasi dengan saldo akun `Utang PBJT Restoran`.
6. Kas dan mutasi tidak berubah: uang yang diterima sudah termasuk PBJT.
7. Qty Produk: memakai amount per item (belum pajak), tidak berubah. Penyebut kontribusi memakai omzet baru.

## 5. Aplikasi POS (klien)

Kode aplikasi POS tidak ada di repo ini, jadi bagian ini adalah kontrak API yang harus dipenuhi. Yang perlu dikonfirmasi: apakah aplikasi memakai endpoint `api/pos.py` dan membuat POS Invoice lewat REST, dan apakah ada jalur offline.

- **API (`api/pos.py`):** `get_user_profile` menambah `pbjt: {channels: ["Dine In"], rate, included, template}` dari template POS Profile, supaya aplikasi tidak menulis tarif sendiri.
- **Keranjang:** saat channel Dine In, tampilkan Subtotal, Diskon, PBJT 10%, Total. Channel lain tanpa baris pajak. Ganti channel menghitung ulang.
- **Jangan mengirim baris pajak dari aplikasi.** Server yang memasang (bagian 2). Angka di aplikasi hanya estimasi dengan rumus sama.
- **Struk:** baris PBJT terpisah, teks "Harga belum termasuk PBJT 10%", NPWPD/NPWP dan nama usaha dari Company.
- **Meja QR (`q.html`, `api/qr_order.py`):** tampilkan PBJT dan total di halaman pelanggan; `POS QR Order` menyimpan `pbjt_amount` dan `grand_total`.
- **Tutup kasir:** selisih tetap dihitung dari pembayaran (sudah termasuk PBJT).

## 6. Urutan kerja

1. **Persiapan (0,5 hari):** jawaban client (tarif, harga termasuk/tidak, NPWPD), backup `bench backup` site pos.
2. **Setup NextERP (0,5 hari):** akun, template, custom field, patch seed.
3. **Hook PBJT + pengujian server (1 hari):** skenario di bagian 7.
4. **Laporan owner + export (1,5–2 hari).**
5. **Ciwaringin soft-remove + daftar cabang stok (0,5 hari).**
6. **API dan aplikasi POS + QR (tergantung tim aplikasi, minimal 1–2 hari).**
7. **Go-live per cabang:** aktifkan `custom_pbjt_template` satu cabang dulu (Merdeka), pantau 2–3 hari, lalu Dramaga dan Sukahati.

## 7. Skenario uji wajib

Dine In satu item · Dine In dengan diskon (pecahan) · Takeaway dan ojol tanpa pajak · ganti channel Dine In ke Takeaway pada draft · retur Dine In · meja QR sampai bayar · tutup kasir dan selisih kas · Ringkasan vs Riwayat vs Export sama angkanya · saldo akun `Utang PBJT` = total PBJT laporan · profile tanpa template tidak kena pajak.

## 8. Risiko

- Omzet di laporan owner turun di tampilan (PBJT dipisah) dibanding hitungan lama; beri catatan ke owner.
- Perubahan di server disalin ke `site-packages` container; harus masuk image saat rebuild.
- Invoice Dine In yang sudah submit sebelum go-live tidak dihitung ulang.

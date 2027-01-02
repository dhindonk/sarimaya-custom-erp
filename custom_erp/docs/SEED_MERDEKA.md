# Seeder data uji POS Merdeka

Perintah (di server pos, satu kali):

```
bench --site pos.sarimaya.id execute custom_erp.setup.seed_demo.run            # seed penuh
bench --site pos.sarimaya.id execute custom_erp.setup.seed_demo.run --kwargs '{"resume": 1}'   # lanjutkan yang terputus
bench --site pos.sarimaya.id execute custom_erp.setup.wipe_transactions.wipe --kwargs '{"confirm": 1}'   # hapus SEMUA transaksi
```

Backup dulu (`bench --site pos.sarimaya.id backup --with-files`). Wipe menghapus semua transaksi cabang mana pun, bukan hanya seed.
Tanda seed: `remarks` / catatan diawali `[SEED]`, `po_no` diawali `SEED-`.

## Skenario yang tersedia

| Halaman | Data |
|---|---|
| Owner Ringkasan | POS Invoice 1 Des 2026 s/d hari ini, 5 channel (Dine In, Takeaway, GoFood, GrabFood, ShopeeFood), 4 metode bayar + platform, puncak jam makan, pembanding periode sebelumnya, filter Hari Ini / Kemarin / 1–15 / 16–akhir / Bulanan / Tahunan / Custom |
| Qty Produk | Menu Satuan, Paket Komplit, Paket WOW dengan bobot popularitas berbeda |
| Riwayat Transaksi | > 400 POS Invoice (paginasi), status Paid / Return / Consolidated / Draft (3 draft hari ini); tab Sales Invoice: 7 tagihan non-POS (lunas, sebagian, lewat jatuh tempo) |
| POS Invoice khusus | kembalian tunai, diskon, harga diturunkan kasir, ongkos kirim Takeaway, nomor meja, nomor pesanan platform, catatan pesanan, retur |
| Pre-Order & Tagihan | 19 Sales Order: belum bayar, DP 25–50% (tunai dan transfer), lunas di muka, draft, hari ini, besok, lusa (ada Pepes Ikan), sampai 8 hari ke depan; 7 Sales Invoice tagihan |
| Bahan Baku & Stok | stok awal, kirim harian 8 hari, kirim hari ini (bisa diedit), Real Stok 9 hari (selisih lebih dan kurang), rusak, terbuang, catatan kasir, hari ini baru sebagian dihitung, PO hari ini dan lusa |
| Kas & Mutasi (disembunyikan) | modal awal, setor, pengeluaran, penyesuaian, 2 mutasi menunggu verifikasi, buka kas, tutup kas dengan selisih −Rp12.500, Payment Entry tunai |
| Kasir | halaman stok, menu POS, dan kas memakai data yang sama |

## Catatan teknis
- ERPNext hanya menerima POS Invoice bila ada POS Opening Entry Open dengan tanggal mulai hari ini. Seeder membuka kas "hari ini" dulu, mengisi data lama, lalu memindahkan jam buka ke kemarin 07:00 sebelum menutup kas.
- Penutupan kas kemarin mengonsolidasi 15 POS Invoice menjadi Sales Invoice (`is_consolidated = 1`, tidak tampil di Riwayat).
- Pesanan Dine In/ojol gagal dikonsolidasi sebelum opsi `custom_order_source` di Sales Invoice dan Sales Order diperluas ke GoFood/GrabFood/ShopeeFood (fixture `custom_field.json`).

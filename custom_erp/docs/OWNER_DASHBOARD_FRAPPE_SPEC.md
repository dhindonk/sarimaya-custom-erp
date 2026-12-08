# Sarimaya OPS — Owner Dashboard, History & Export (Excel/PDF) Specification for Frappe Custom App

> **Tujuan Dokumen:** Blueprint teknis 100% presisi untuk AI Agent / Engineer yang meng-clone fitur **Owner Dashboard**, **History Owner**, serta seluruh **Export Excel (`.xlsx`) dan PDF** dari aplikasi mobile Flutter (`Sarimaya OPS`) ke **Frappe / NextERP Custom App** agar UI, perhitungan metrik, dan hasil file Excel/PDF **identik 100%** (format, layout, merge cell, lebar kolom, tinggi baris, warna hex, font, dan urutan data).
>
> **Target Stack:** Frappe Custom App — Backend Python (`openpyxl` untuk Excel, `WeasyPrint` / `frappe.utils.pdf` untuk PDF) + Web UI (Frappe UI / Vue / React atau Frappe Desk Page).

---

## 1. Prompt / Instruksi Sistem untuk AI Agent Frappe

Gunakan dokumen ini sebagai kontrak implementasi:
1. Bangun 1 halaman web terpadu (atau 2 tab: **Ringkasan & Produk** + **History & Analitik Waktu**) untuk role `Owner` / `System Manager`.
2. Gunakan query/endpoint data yang sudah ada di NextERP (`owner_dashboard`, `owner_product_detail`, `export_data`, serta `POS Invoice` & `Sales Invoice`) — atau panggil fungsi Python internal yang sama agar angka di web dan mobile **selalu identik**.
3. Untuk **Export Excel (`.xlsx`)**, implementasikan 4 workbook menggunakan `openpyxl` dengan warna, font, border, merge cell, lebar kolom, tinggi baris, format angka, dan nama file **persis** seperti Bagian 5.
4. Untuk **Export PDF (`.pdf`)**, implementasikan dokumen 6 halaman (campuran A4 Portrait & A4 Landscape) menggunakan `WeasyPrint` (HTML/CSS `@page` named pages + inline SVG untuk chart) **persis** seperti Bagian 6.

---

## 2. Design Tokens & Palet Warna Exact

### 2.1 UI & PDF Color Palette
| Token | Hex | Kegunaan |
|---|---|---|
| `primary` | `#2B8159` | Warna utama brand, header tabel PDF, garis utama chart, angka total |
| `primaryLight` / `successBg` | `#E8F3EC` | Background growth naik, badge rank #2–#3, badge channel Semua |
| `error` | `#CF4040` | Growth turun |
| `errorBg` | `#FCEBEB` | Background growth turun |
| `warningBg` / `warningOnBg` | `#FBF1DD` / `#8A5A10` | Rank badge #1 |
| `neutral100` | `#F4F4F1` | Pill kontribusi, rank #4+, channel default bg |
| `neutral500` | `#6B6B64` | Subtitle, rank #4+ text |
| `neutral600` | `#48483F` | Teks sekunder, label |
| `neutral700` | `#2A2A24` | Teks utama, judul PDF |
| `peakRed` | `#EF4444` | Titik & legend Jam Sibuk (Peak Hours) |
| `slowGreen` | `#10B981` | Titik & legend Jam Lambat (Slow Hours) |

### 2.2 Order Source Colors & Fixed Order
Urutan standar 5 channel di UI & PDF (`OrderSourceOption.all`):
1. `Dine In` — `#1F7489`
2. `Takeaway` — `#7123FD`
3. `ShopeeFood` — `#FF7A00` (badge bg `#FFE0B2` @ 35% opacity)
4. `GoFood` — `#D81B21` (badge bg `#FFCDD2` @ 35% opacity)
5. `GrabFood` — `#00B14F` (badge bg `#B9F5CC` @ 35% opacity)
- Fallback/unknown: `#9E9E9E`

> **Penting:** Untuk **Excel**, urutan standar 5 channel (`standardChannels`) adalah:
> `['Dine In', 'GoFood', 'GrabFood', 'ShopeeFood', 'Takeaway']` *(berbeda urutan dengan PDF!)*.

### 2.3 Invoice Status Badges
| `docstatus` | Label | Background | Dot | Text |
|---|---|---|---|---|
| `1` | `Paid` | `#ECFDF5` | `#10B981` | `#065F46` |
| `2` | `Cancelled` | `#FFF1F2` | `#EF4444` | `#991B1B` |
| `0` / lainnya | `Draft` | `#FFFBEB` | `#F59E0B` | `#92400E` |

---

## 3. Data Sources & Filter Contracts

### 3.1 Endpoints & Query Params
1. **`GET /api/method/owner_dashboard`**
   - `filter_type`: `'daily' | 'weekly' | 'monthly' | 'yearly' | 'range'` (default `'daily'`)
   - `date`: `YYYY-MM-DD` (dipakai saat `filter_type != 'range'`)
   - `from_date`, `to_date`: `YYYY-MM-DD` (dipakai saat `filter_type == 'range'`)
   - `year`, `month` (opsional)
   - `order_source_filter`: `'all' | 'aggregated' | 'GoFood' | 'GrabFood' | 'ShopeeFood' | 'Dine In' | 'Takeaway'` (default UI: `'aggregated'`)
   - `branch_filter`: `POS Profile` name (kosong/omit = Semua Cabang)
2. **`GET /api/method/owner_product_detail`**
   - Parameter sama + `item_code` (wajib). Mengembalikan `message` berisi ringkasan produk + list `invoices`.
3. **`GET /api/method/export_data`**
   - Parameter sama dengan `owner_dashboard`.
   - Mengembalikan `message` dengan 3 key utama:
     - `daily_sales_export`
     - `product_intelligence`
     - `customer_sales_breakdown`
4. **History Invoices (gabungan `POS Invoice` + `Sales Invoice` non-POS `is_pos != 1`)**:
   - Filter `posting_date` (`=` jika 1 hari, `between [fromDate, toDate]` jika range).
   - Urutan default: `posting_date DESC, posting_time DESC, creation DESC`.
   - Filter channel dilakukan dengan mencocokkan `custom_order_source` terhadap daftar sumber terpilih.

### 3.2 Preset Filter Periode
| Key | Label UI | Mapping Query |
|---|---|---|
| `daily` / `today` | `Hari Ini` | `filter_type='daily'`, `date=today` |
| `yesterday` | `Kemarin` | `filter_type='daily'`, `date=yesterday` |
| `tanggal1_15` | `Awal Bulan` | `filter_type='range'`, tgl 1 s/d 15 bulan berjalan |
| `tanggal16_end` | `Akhir Bulan` | `filter_type='range'`, tgl 16 s/d hari terakhir bulan berjalan |
| `range` | `Kustom` | `filter_type='range'`, `from_date` s/d `to_date` |

---

## 4. Spesifikasi UI: Dashboard Owner + History Owner (Gabungan)

### 4.1 Header & Kontrol Filter
- **Filter Periode** (preset di atas + Date Range Picker).
- **Filter Cabang**: `Semua Cabang` (`''`) + daftar `POS Profile`.
- **Filter Sumber Order**:
  - Mode Dashboard: dropdown single-select (`Semua Sumber` (`all`), `Digabungkan` (`aggregated`), `GoFood`, `GrabFood`, `ShopeeFood`, `Dine In`, `Takeaway`).
  - Mode History: multi-select checkbox 5 channel (`Dine In`, `Takeaway`, `ShopeeFood`, `GoFood`, `GrabFood`) + `Clear All`.
- **Tombol Export**: membuka dialog 2 langkah (tanpa Google Sheets):
  - **Step 1 — Pilih Format Laporan**:
    1. `Omset per Channel` (`Ringkasan transaksi & omset per channel penjualan`)
    2. `Ringkasan Produk` (`Total penjualan & omset gabungan per item menu`)
    3. `Produk Lengkap` (`Detail produk dipisah per saluran & grup kategori`)
    4. `Customer & Menu` (`Rincian pesanan per customer & matriks menu A-Z`)
    5. `Dokumen PDF Transaksi` (`Cetak dokumen laporan siap dibagikan`)
  - **Step 2 — Aksi**: Download `.xlsx` (untuk 1–4) atau Download / Print `.pdf` (untuk 5).

### 4.2 KPI Summary Card (`message.sales_summary` + `message.growth`)
- **Angka Utama (`Total Penjualan`)**: `sales_summary.total_sales` (format `Rp X.XXX`).
- **Growth Badge**: `growth.growth_percentage` (`X.X%`), panah naik hijau (`#E8F3EC`/`#2B8159`) jika `>= 0`, panah turun merah (`#FCEBEB`/`#CF4040`) jika `< 0`.
- **3 Mini KPI**:
  1. `Transaksi`: `sales_summary.total_transaction` (int)
  2. `Item Terjual`: `sales_summary.total_items_sold` (`X pcs`)
  3. `Rata-rata/Trx`: `sales_summary.avg_transaction` (format ringkas: `>= 1B` → `Rp X.XM`, `>= 1M` → `Rp X.XJt`, `>= 1K` → `Rp XRb`)

### 4.3 Tren Penjualan 7 Hari Terakhir (`message.sales_trend_7_days`)
- Bar chart 7 hari terakhir, label hari 2 huruf (`Se`, `Sl`, `Ra`, dst.), label nominal ringkas di atas bar. Bar hari terakhir warna solid `#2B8159`, bar lainnya opacity proporsional `0.25..0.70`.

### 4.4 Performa Produk (`message.product_intelligence`) & Detail Produk
- **Sorting (client-side)**: `Omset` (`total_revenue`, default DESC), `Kuantitas` (`total_qty`), `Nama` (`item_name`). Klik ulang toggle ASC/DESC.
- **Setiap baris produk menampilkan**:
  - Rank badge (`#1` kuning `#FBF1DD`/`#8A5A10`, `#2-#3` hijau `#E8F3EC`/`#2B8159`, `#4+` abu `#F4F4F1`/`#6B6B64`).
  - `item_name`, channel badge, `total_revenue` (`Rp X.XXX`), progress bar relatif terhadap `maxRevenue` produk #1.
  - Qty: `<submitted_qty> pcs` (atau `<submitted_qty> (draf: <draft_qty>) pcs` jika `draft_qty > 0`).
  - Pill kontribusi: `<contribution_percentage.toFixed(1)>%`.
- **Klik Produk → Detail Produk (`owner_product_detail`)**:
  - Summary Card: `Total Qty` (`X pcs`), `Total Revenue`, `Submitted` (`#2B8159`), `Draft` (`#757575`), `Jumlah Invoice` (`X transaksi`).
  - Daftar `invoices` terkait produk tersebut (klik baris membuka Detail Invoice).

### 4.5 Tren Penjualan & Analitik Waktu (dari History Owner)
*(Hanya menghitung invoice lunas: `docstatus == 1`)*
- **Accordion 1 — `Tren Penjualan`**:
  - Toggle metrik: `Order` (jumlah transaksi) vs `Revenue` (default `Revenue`).
  - Granularitas: harian (`YYYY-MM-DD`) jika rentang `<= 31` hari, bulanan (`YYYY-MM`) jika `> 31` hari (bucket kontinu tanpa bolong).
  - **Summary per Sumber Order**: daftar channel aktif (`total > 0`) beserta persentase (`%`) dan nominal/jumlah order + baris `Total`.
  - **Grafik Tren**: Multi-line cubic bezier curve per channel (opacity 65%) + garis total tebal `#2B8159` dengan area gradient fill (18% → 0%).
- **Accordion 2 — `Analisis Waktu Operasional` (Per Jam 00–23)**:
  - Toggle metrik: `Order` (default) vs `Revenue`.
  - Ekstraksi jam: ambil jam dari `posting_time`; jika kosong/`00:00:00`, fallback ke jam dari `creation`.
  - **Formula Peak & Slow Hours** (dihitung hanya dari jam aktif `orderCount > 0`):
    - `avgOrders = totalOrders / activeBuckets.length`
    - **Peak Hours (`Jam Sibuk`)**: `orderCount > avgOrders * 1.5` (titik `#EF4444`)
    - **Slow Hours (`Jam Lambat`)**: `orderCount < avgOrders * 0.5` (titik `#10B981`)
    - **Normal**: sisanya (titik `#2B8159`)
  - Summary Box: `Total Pesanan`, `Total Revenue`, daftar `Jam Sibuk` (urut desc), daftar `Jam Lambat` (urut asc).
  - Interactive Line Chart: klik/hover titik jam menampilkan popup detail (`HH:00`, status badge, `Jumlah Order`, `Revenue`, rincian per `Sumber Order`).

### 4.6 Daftar & Detail Transaksi / Invoices
- **Pagination**: 20 item per halaman (infinite scroll / load more).
- **Setiap kartu/baris Invoice menampilkan**:
  - `name` (nomor invoice) + Status Badge (`Paid`/`Draft`/`Cancelled`).
  - `posting_date`, jam `creation`–`modified` (`HH:mm - HH:mm`), `custom_order_source` (berwarna).
  - Durasi pengerjaan (`modified - creation`, format `X detik` / `X menit Y detik` / `X jam Y menit`).
  - Chip `custom_pin_order` & `custom_number_platform` (dipotong >10 karakter), dan `grand_total` (`Rp X.XXX`).
- **Detail Invoice (Modal / Drawer)** — ambil dokumen penuh `POS Invoice/{name}` atau `Sales Invoice/{name}`:
  1. **Informasi Pesanan**: `Tanggal`, `Waktu`, `Sumber Pesanan`, `Customer`, `No. HP Customer` (fallback dari master `Customer.mobile_no` jika di invoice kosong), `PIN`, `No. Pesanan`, `Invoice`, `Status Pembayaran`.
  2. **Informasi Penerima** *(jika ada)*: `Nama Penerima`, `No. HP Penerima`, `Alamat Pengiriman` (disembunyikan untuk `Dine In`), `Lokasi Pengiriman`.
  3. **Catatan Pesanan** *(jika ada)*: `custom_order_note`.
  4. **Item Pesanan**: `qty` (`Xx`), `item_name`, `rate`, `amount`, `custom_item_note`.
  5. **Ringkasan & Riwayat Pembayaran**: `Subtotal`, `Diskon`, `Total Tagihan`, `Sudah Dibayar`, `Sisa Pelunasan`, `Metode Pembayaran`, dan daftar `payments[]`.

---

## 5. Spesifikasi 100% Exact Export Excel (`.xlsx` via `openpyxl`)

### 5.1 Shared Styling Config (`ExportStylingConfig`)
Semua 4 workbook Excel menggunakan palet hijau yang **sama persis** (tidak ada warna per-channel di Excel):

| Style Name | Fill (Hex ARGB) | Font Color | Font | Bold | Size | H-Align | V-Align | Number Format |
|---|---|---|---|---|---|---|---|---|
| `titleStyle` | `FF2D6B47` | `FFFFFFFF` | `Arial` | `True` | `12` | `center` | `center` | General |
| `subtitleStyle` | `FF4CA771` | `FFFFFFFF` | `Arial` | `True` | `10` | `center` | `center` | General |
| `columnHeaderStyle` | `FF2D6B47` | `FFFFFFFF` | `Arial` | `True` | `10` | `center` | `center` | General |
| `textStyle(even)` | `FFE8F5ED` / `FFFFFFFF` | `FF1A3328` | `Arial` | `False` | `10` | `center` | `center` | General |
| `textStyleLeft(even)` | `FFE8F5ED` / `FFFFFFFF` | `FF1A3328` | `Arial` | `False` | `10` | `left` | `center` | General |
| `numberStyle(even)` | `FFE8F5ED` / `FFFFFFFF` | `FF1A3328` | `Arial` | `False` | `10` | `center` | `center` | General (int) |
| `currencyStyle(even)` | `FFE8F5ED` / `FFFFFFFF` | `FF1A3328` | `Arial` | `False` | `10` | `left` | `center` | `"Rp"#,##0` |
| `currencyCenterStyle(even)` | `FFE8F5ED` / `FFFFFFFF` | `FF1A3328` | `Arial` | `False` | `10` | `center` | `center` | `"Rp"#,##0` |
| `totalLabelStyle` | `FF2D6B47` | `FFFFFFFF` | `Arial` | `True` | `10` | `center` | `center` | General |
| `totalNumberStyle` | `FF2D6B47` | `FFFFFFFF` | `Arial` | `True` | `10` | `center` | `center` | General (int) |
| `totalCurrencyStyle` | `FF2D6B47` | `FFFFFFFF` | `Arial` | `True` | `10` | `center` | `center` | `"Rp"#,##0` |

- **Border pada setiap sel yang di-style**: `thin`, warna `FFA8D5B5` di keempat sisi (`left`, `right`, `top`, `bottom`).
- **Italic**: tidak pernah digunakan (`False`).
- **Format Tanggal Subtitle**: `'Tanggal <d MMMM yyyy id_ID startDate> – <d MMMM yyyy id_ID endDate>'` (pakai *en-dash* `–`).
- **Smart Filename (`<prefix>_<dateStr>.xlsx`)** *(bulan bahasa Indonesia)*:
  - Hari sama: `<prefix>_27 Maret 2026.xlsx`
  - Bulan & tahun sama: `<prefix>_1 - 15 Maret 2026.xlsx`
  - Beda bulan/tahun: `<prefix>_2 Feb - 3 Maret 2026.xlsx`
- **Hapus sheet default `Sheet` / `Sheet1`**, hanya sisakan 1 sheet sesuai spesifikasi.

---

### 5.2 Workbook 1 — Omset per Channel
- **Filename**: `Omset_<dateStr>.xlsx`
- **Sheet Name**: `Omset per Channel`
- **Sumber Data**: `export_data.message.daily_sales_export`
- **Header Rows** *(1-indexed openpyxl)*:
  - Row 1 (height `26`): Merge `A1:F1`, value `'LAPORAN PENJUALAN'`, style `titleStyle`
  - Row 2 (height `20`): Merge `A2:F2`, value `'Tanggal <start> – <end>'`, style `subtitleStyle`
  - Row 3 (height `8`): Spacer kosong
  - Row 4 (height `22`): Header kolom, style `columnHeaderStyle`
- **Kolom (A–F)**:
  | Col | Header | Width | Data Style | Format |
  |---|---|---|---|---|
  | `A` | `Tanggal` | `15` | `textStyle(even)` | `yyyy-MM-dd` |
  | `B` | `Channel` | `15` | `textStyleLeft(even)` | Text |
  | `C` | `Jumlah Pesanan` | `18` | `numberStyle(even)` | Int |
  | `D` | `Omset` | `22` | `currencyStyle(even)` | `"Rp"#,##0` |
  | `E` | `Subtotal Pesanan` | `18` | `numberStyle(even)` | Int |
  | `F` | `Total Omset` | `22` | `currencyCenterStyle(even)` | `"Rp"#,##0` |
- **Aturan Data & Merge (mulai Row 5)**:
  - Group per `date`, urutkan tanggal **ascending**.
  - Di dalam setiap tanggal, tulis **selalu 5 baris** mengikuti urutan fixed `['Dine In', 'GoFood', 'GrabFood', 'ShopeeFood', 'Takeaway']` (isi `0` / `0.0` jika channel tidak ada transaksi).
  - **Alternating stripe per grup tanggal** (`even = dateIdx % 2 == 0`; seluruh 5 baris dalam 1 tanggal memakai warna latar yang sama).
  - **Vertical merge per blok 5 baris tanggal** (`firstRow..firstRow+4`): merge kolom `A` (`Tanggal`), kolom `E` (`Subtotal Pesanan`), dan kolom `F` (`Total Omset`).
- **Grand Total Row**:
  - 1 baris kosong spacer (default height), lalu baris Total (height `22`):
    - Merge `A:D` = `'TOTAL'` (`totalLabelStyle`), `E` = `sum(daily_total_orders)` (`totalNumberStyle`), `F` = `sum(daily_total_revenue)` (`totalCurrencyStyle`).

---

### 5.3 Workbook 2 — Ringkasan Produk (Gabungan)
- **Filename**: `Ringkasan_Produk_<dateStr>.xlsx`
- **Sheet Name**: `Ringkasan Produk`
- **Sumber Data**: `export_data.message.product_intelligence`
- **Header Rows**:
  - Row 1 (height `26`): Merge `A1:E1`, value `'LAPORAN PRODUK LENGKAP - GABUNGAN'`, style `titleStyle`
  - Row 2 (height `20`): Merge `A2:E2`, value `'Tanggal <start> – <end>'`, style `subtitleStyle`
  - Row 3 (height `8`): Spacer kosong
  - Row 4 (height `22`): Header kolom, style `columnHeaderStyle`
- **Kolom (A–E)**:
  | Col | Header | Width | Data Style | Format |
  |---|---|---|---|---|
  | `A` | `Nama Item` | `40` | `textStyleLeft(even)` | Text (`item_name`, default `'Unknown Item'`) |
  | `B` | `Grup Item` | `20` | `textStyle(even)` | Text (`item_group`, strip regex `\s*-\s*(GRB|GFD|SHP)\s*$`) |
  | `C` | `Jumlah Terjual` | `20` | `numberStyle(even)` | Int (`int(total_qty)`) |
  | `D` | `Harga Sebelum Diskon` | `25` | `currencyStyle(even)` | `"Rp"#,##0` (`revenue_before_discount`) |
  | `E` | `Total Omset` | `25` | `currencyStyle(even)` | `"Rp"#,##0` (`revenue_after_discount`) |
- **Aturan Data (mulai Row 5)**:
  - Pertahankan urutan persis dari `product_intelligence` (tanpa re-sort).
  - Alternating stripe **per baris** (`rowIdx_0based % 2 == 0` → `FFE8F5ED`).
- **Grand Total Row**:
  - 2 baris kosong spacer (baris pertama default height, baris kedua height `8`), lalu baris Total (height `22`):
    - Merge `A:B` = `'TOTAL'` (`totalLabelStyle`), `C` = `sum(total_qty)` (`totalNumberStyle`), `D` = `sum(revenue_before_discount)` (`totalCurrencyStyle`), `E` = `sum(revenue_after_discount)` (`totalCurrencyStyle`).

---

### 5.4 Workbook 3 — Produk Lengkap (Dipisah per Channel)
- **Filename**: `Produk_Lengkap_<dateStr>.xlsx`
- **Sheet Name**: `Produk Lengkap`
- **Sumber Data**: `export_data.message.product_intelligence`
- **Header Rows**:
  - Row 1 (height `26`): Merge `A1:E1`, value `'LAPORAN PRODUK LENGKAP - PER CHANNEL'`, style `titleStyle`
  - Row 2 (height `20`): Merge `A2:E2`, value `'Tanggal <start> – <end>'`, style `subtitleStyle`
  - Row 3 (height `8`): Spacer kosong
  - Row 4 (height `22`): Header kolom, style `columnHeaderStyle`
- **Kolom (A–E)**:
  | Col | Header | Width | Data Style | Format |
  |---|---|---|---|---|
  | `A` | `Nama Item` | `40` | `textStyleLeft(even)` | Text (hanya diisi di baris channel pertama; `''` di 4 baris berikutnya) |
  | `B` | `Grup Item` | `20` | `textStyle(even)` | Text (strip suffix channel; hanya diisi di baris channel pertama) |
  | `C` | `Channel` | `15` | `textStyleLeft(even)` | Text |
  | `D` | `Jumlah Terjual` | `20` | `numberStyle(even)` | Int |
  | `E` | `Omset` | `25` | `currencyStyle(even)` | `"Rp"#,##0` |
- **Aturan Data (mulai Row 5)**:
  - Group per `item_name`, lalu urutkan `item_name` **A–Z ascending**.
  - Untuk setiap item, tulis 5 baris mengikuti `['Dine In', 'GoFood', 'GrabFood', 'ShopeeFood', 'Takeaway']` (missing channel = `0` / `0.0`).
  - **Tidak ada vertical merge** pada baris data.
  - Alternating stripe **per baris** (`rowIdx_0based % 2 == 0` → `FFE8F5ED`).
- **Grand Total Row**:
  - 2 baris kosong spacer (baris kedua height `8`), lalu baris Total (height `22`):
    - Merge `A:C` = `'TOTAL'` (`totalLabelStyle`), `D` = `sum(qty)` (`totalNumberStyle`), `E` = `sum(revenue)` (`totalCurrencyStyle`).

---

### 5.5 Workbook 4 — Customer & Menu Breakdown (Dual Side-by-Side Table)
- **Filename**: `Customer_Menu_<dateStr>.xlsx`
- **Sheet Name**: `Customer & Menu`
- **Sumber Data**: `export_data.message.customer_sales_breakdown` (fallback: agregasi `POS Invoice Item` + `Sales Invoice Item` dengan `docstatus == 1` dan `qty > 0`).
- **Normalisasi**:
  - Customer kosong → `'Tanpa Nama'`.
  - Item: strip trailing `'-GFD'`, `'-GRB'`, `'-SHP'`; kumpulkan semua nama menu unik dan urutkan **A–Z** (`menus[0..N-1]`).
  - Group per `date` (ascending) → `customer` (urutan kemunculan) → `sum(qty)` per menu.
- **Header Rows**:
  - Row 1 (height `26`): Merge `A1:D1` **saja** (di atas Tabel 1), value `'LAPORAN PENJUALAN'`, style `titleStyle`
  - Row 2 (height `20`): Merge `A2:D2` **saja**, value `'Tanggal <start> – <end>'`, style `subtitleStyle`
  - Row 3 (height `8`): Spacer kosong
  - Row 4 (height `22`): Header Tabel 1 (`A..D`) dan Tabel 2 (`F..(G+N)`), style `columnHeaderStyle`. Kolom `E` kosong tanpa style.
- **Kolom**:
  | Col | Tabel | Header | Width | Data Style |
  |---|---|---|---|---|
  | `A` (1) | T1 | `Tanggal` | `16` | `textStyle(even)` |
  | `B` (2) | T1 | `Nama Customer` | `24` | `textStyleLeft(even)` |
  | `C` (3) | T1 | `Jumlah Pesanan` | `16` | `numberStyle(even)` |
  | `D` (4) | T1 | `Subtotal Pesanan` | `18` | `numberStyle(even)` |
  | `E` (5) | Spacer | *(kosong)* | `4` | *(unstyled)* |
  | `F` (6) | T2 | `Tanggal` | `16` | `textStyle(even)` |
  | `G .. (6+N)` | T2 | `<Nama Menu A-Z>` | `18` / kolom | `numberStyle(even)` |
  | `7+N` | T2 | `Subtotal Pesanan` | `18` | `numberStyle(even)` |
- **Aturan Data (mulai Row 5)**:
  - Tinggi setiap baris data: **`20`**.
  - Alternating stripe **per baris** (`rowIdx_0based % 2 == 0`).
  - Jika dalam 1 tanggal ada `> 1` customer, lakukan **vertical merge** (`startRow..endRow`) pada: Col `A` (T1 Tanggal), Col `D` (T1 Subtotal), Col `F` (T2 Tanggal), dan Col terakhir T2 (`Subtotal Pesanan`).
- **Grand Total Row**:
  - 1 baris spacer (height `8`), lalu baris Total (height `22`):
    - T1: Merge `A:B` = `'TOTAL'` (`totalLabelStyle`), `C` = `grandTotalOrders` (`totalNumberStyle`), `D` = `''` (`totalLabelStyle`).
    - `E`: kosong.
    - T2: `F` = `'TOTAL'` (`totalLabelStyle`), `G..(6+N)` = total qty masing-masing menu (`totalNumberStyle`), kolom terakhir = `grandTotalOrders` (`totalNumberStyle`).

---

## 6. Spesifikasi 100% Exact Export PDF (`WeasyPrint` / `frappe.utils.pdf`)

- **Filename**: `Laporan_Sarimaya_<dateStr>.pdf` (pola `<dateStr>` sama dengan Excel).
- **Document Metadata**: Title `'Laporan History Sarimaya'`, Author `'Sarimaya OPS'`.
- **Font**: `Plus Jakarta Sans` Regular & Bold (fallback `Helvetica`).
- **Margin**: `40pt` semua sisi di seluruh halaman.
- **Footer / Nomor Halaman**: **Tidak ada**.
- **Data Basis**: Hanya invoice lunas (`docstatus == 1`).
- **Repeated Header di setiap halaman (Page 1–6)**:
  - Kiri: `'Imah Bancakan Sarimaya'` (16pt Bold `#2B8159`) + `'Laporan Analisis Penjualan'` (14pt Regular `#2A2A24`).
  - Kanan: `<dateRangeLabel>` (14pt Bold `#2A2A24`, en-dash diganti `-`) + `'Dicetak: dd MMM yyyy HH:mm'` (10pt Regular `#757575`).
  - Diikuti jarak `24pt`, garis horizontal tipis (`#E0E0E0`), dan jarak `24pt`.

### Susunan 6 Halaman Exact:
1. **Page 1 — A4 Portrait (`Executive Summary + Rincian Sumber Order`)**:
   - **Summary Strip** (border `0.75pt #E0E0E0`, radius `6pt`, 3 kolom sama lebar dipisah divider vertikal `0.75pt #EEEEEE`):
     1. `TOTAL PENDAPATAN` (8.5pt uppercase `#757575`) → `Rp X.XXX` (15pt Bold `#2B8159`)
     2. `TOTAL PESANAN` → `X` (15pt Bold `#2A2A24`)
     3. `RATA-RATA / PESANAN` → `Rp X.XXX` (`round(totalRevenue / totalOrders)`)
   - **Judul Seksi**: `'Rincian Sumber Order'` (16pt Bold `#2A2A24`).
   - **Tabel (5 kolom)** — header bg `#2B8159`, teks putih 10pt Bold, border `0.5pt #E0E0E0`, cell padding `8pt`:
     - Kolom: `['Sumber Order', 'Total Transaksi', '% Transaksi', 'Total Revenue', '% Revenue']`
     - Format nilai: `<N>x`, `<P.P>%` (1 desimal), `Rp X.XXX`.
     - Urutan baris: `Dine In`, `Takeaway`, `ShopeeFood`, `GoFood`, `GrabFood` (lalu sumber tambahan jika ada), diakhiri baris `'Total Keseluruhan'` (`100%`).
2. **Page 2 — A4 Landscape (`Grafik Tren Pendapatan (Revenue)`)**:
   - Multi-line SVG chart (tinggi `240pt`, 4 garis grid horizontal + grid vertikal per tanggal `0.5pt #E0E0E0`, warna garis sesuai Order Source).
   - Y-axis max = `maxVal * 1.15` (min `1`), label ringkas (`X.Xjt` / `Xrb`).
   - X-axis label `dd/MM` (8pt, atau 6.5pt jika >15 hari; throttle jika >31 hari).
   - Legend horizontal terpusat di bawah chart (dot 6pt).
3. **Page 3 — A4 Landscape (`Grafik Tren Order / Transaksi`)**:
   - Layout identik dengan Page 2, metrik jumlah order, Y-axis max = `ceil(maxVal * 1.15 / 4) * 4` (min `4`).
4. **Page 4 — A4 Portrait MultiPage (`Tabel Tren Pendapatan (Revenue)`)**:
   - Header bg `#2B8159` 8pt Bold putih, cell 8pt, padding `4pt 6pt`.
   - Kolom: `['Tanggal', ...activeSources (urut OrderSourceOption.all), 'Total']`.
   - Format tanggal: `'Senin, dd/MM/yyyy'` (hari bahasa Indonesia). Nilai: `Rp X.XXX`. Baris akhir: `'Total'`.
5. **Page 5 — A4 Portrait MultiPage (`Tabel Tren Order / Transaksi`)**:
   - Struktur identik Page 4, nilai diformat `'<N>x'`.
6. **Page 6 — A4 Portrait (`Analisis Waktu Operasional`)**:
   - Line chart per jam (`minHour..maxHour` dari jam aktif, mengisi jam kosong di tengah dengan `0`), tinggi `150pt`, garis `#2B8159` 2pt, memplot `orderCount`.
   - Y-axis max = `ceil(maxVal * 1.15 / 4) * 4` (min `4`).
   - Titik (radius `3.5pt`): `#EF4444` (`Peak Hours`, `> avg * 1.5`), `#10B981` (`Slow Hours`, `< avg * 0.5`), `#2B8159` (`Normal`).
   - X-axis: `'HH:00'` ditampilkan pada indeks pertama, terakhir, dan genap.
   - Legend: `'Jam Ramai (Peak Hours)'`, `'Jam Lambat (Slow Hours)'`, `'Jam Normal'`.

---

## 7. Referensi Cepat Mapping `openpyxl` (Python)

```python
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

FILL_PRIMARY_DARK = PatternFill("solid", fgColor="2D6B47")
FILL_PRIMARY_MED  = PatternFill("solid", fgColor="4CA771")
FILL_STRIPE_EVEN  = PatternFill("solid", fgColor="E8F5ED")
FILL_STRIPE_ODD   = PatternFill("solid", fgColor="FFFFFF")

THIN_SIDE = Side(style="thin", color="A8D5B5")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

FONT_TITLE  = Font(name="Arial", size=12, bold=True,  color="FFFFFF")
FONT_HEADER = Font(name="Arial", size=10, bold=True,  color="FFFFFF")
FONT_DATA   = Font(name="Arial", size=10, bold=False, color="1A3328")

NUM_FMT_IDR = '"Rp"#,##0'
```

Untuk PDF multi-orientasi di `WeasyPrint`:
```css
@page { size: A4 portrait; margin: 40pt; }
@page landscape_page { size: A4 landscape; margin: 40pt; }
.landscape { page: landscape_page; }
```

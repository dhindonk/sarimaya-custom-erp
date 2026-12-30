import secrets

import frappe
from frappe.model.document import Document


def generate_unique_qr_token():
    for _ in range(10):
        tok = secrets.token_urlsafe(12)
        if not frappe.db.exists("POS QR Channel", {"qr_token": tok}):
            return tok
    frappe.throw("Gagal membuat QR Token unik. Silakan coba lagi.")


class POSQRChannel(Document):
    def before_insert(self):
        if not self.qr_token:
            self.qr_token = generate_unique_qr_token()

    def validate(self):
        self.title = (self.title or "").strip()
        self.table_no = (self.table_no or "").strip()
        if self.channel_type == "Table" and not self.table_no:
            frappe.throw("Nomor Meja wajib diisi untuk channel tipe Table.")
        if self.channel_type == "External":
            self.table_no = ""

    def onload(self):
        if self.qr_token:
            self.set_onload("order_url", self.get_order_url())

    def get_order_url(self):
        base_url = (frappe.conf.get("qr_public_base_url") or frappe.utils.get_url()).rstrip("/")
        return f"{base_url}/q/{self.qr_token}"

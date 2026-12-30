from frappe.model.document import Document
from frappe.utils import flt


class POSQROrder(Document):
    def validate(self):
        total = 0.0
        for row in self.items or []:
            row.amount = flt(row.qty) * flt(row.rate)
            total += flt(row.amount)
        self.grand_total = total

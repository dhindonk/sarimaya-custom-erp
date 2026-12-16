import frappe
from frappe.model.document import Document


class BranchCashMutation(Document):
    def validate(self):
        if (self.amount or 0) <= 0:
            frappe.throw("Nominal (Amount) harus lebih besar dari 0.")
        if not self.company and self.pos_profile:
            self.company = frappe.db.get_value("POS Profile", self.pos_profile, "company")

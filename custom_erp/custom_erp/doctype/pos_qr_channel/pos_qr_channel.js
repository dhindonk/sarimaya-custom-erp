frappe.ui.form.on("POS QR Channel", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.qr_token) {
			return;
		}

		const getOrderUrl = () =>
			(frm.doc.__onload && frm.doc.__onload.order_url) ||
			`${window.location.origin}/q/${frm.doc.qr_token}`;

		frm.add_custom_button(__("Copy Link Order"), () => {
			const url = getOrderUrl();
			const onCopied = () => {
				frappe.show_alert({
					message: __("Link order disalin: {0}", [url]),
					indicator: "green",
				});
			};
			if (frappe.utils && frappe.utils.copy_to_clipboard) {
				frappe.utils.copy_to_clipboard(url);
				onCopied();
			} else if (navigator.clipboard && navigator.clipboard.writeText) {
				navigator.clipboard.writeText(url).then(onCopied);
			} else {
				frappe.msgprint({ title: __("Link Order"), message: url });
			}
		});

		frm.add_custom_button(__("Download Stiker QR (PDF)"), () => {
			const url = `/api/method/custom_download_qr_sticker?name=${encodeURIComponent(frm.doc.name)}`;
			window.open(url, "_blank");
		});

		frm.add_custom_button(__("Regenerate Token"), () => {
			frappe.confirm(
				__("Token QR lama akan langsung mati dan stiker lama tidak bisa dipakai lagi. Lanjutkan?"),
				() => {
					frappe.call({
						method: "custom_erp.api.qr_order.custom_regenerate_qr_token",
						args: { name: frm.doc.name },
						freeze: true,
						freeze_message: __("Membuat token QR baru..."),
						callback(r) {
							if (r.message && r.message.qr_token) {
								frappe.show_alert({
									message: __("Token QR berhasil diperbarui."),
									indicator: "green",
								});
								frm.reload_doc();
							}
						},
					});
				}
			);
		});
	},
});

frappe.listview_settings["POS QR Channel"] = {
	onload(listview) {
		const downloadByParams = (params) => {
			const qs = new URLSearchParams(params).toString();
			window.open(`/api/method/custom_download_qr_stickers_bulk?${qs}`, "_blank");
		};

		const downloadChecked = () => {
			const names = listview.get_checked_items(true);
			if (!names || !names.length) {
				return false;
			}
			downloadByParams({ names: JSON.stringify(names) });
			return true;
		};

		listview.page.add_actions_menu_item(__("Download Stiker QR (PDF)"), () => {
			if (!downloadChecked()) {
				frappe.msgprint(__("Pilih minimal satu QR Channel terlebih dahulu."));
			}
		});

		listview.page.add_inner_button(__("Download Bulk QR (PDF)"), () => {
			if (downloadChecked()) {
				return;
			}

			let defaultProfile = "";
			const activeFilters = (listview.filter_area && listview.filter_area.get()) || [];
			for (const f of activeFilters) {
				if (f[1] === "pos_profile" && f[2] === "=" && f[3]) {
					defaultProfile = f[3];
					break;
				}
			}

			const dlg = new frappe.ui.Dialog({
				title: __("Download Bulk Stiker QR (PDF)"),
				fields: [
					{
						fieldname: "pos_profile",
						fieldtype: "Link",
						label: __("Cabang (POS Profile)"),
						options: "POS Profile",
						default: defaultProfile,
						description: __("Kosongkan untuk mengunduh semua cabang."),
					},
					{
						fieldname: "only_active",
						fieldtype: "Check",
						label: __("Hanya Channel Aktif"),
						default: 1,
					},
				],
				primary_action_label: __("Download PDF"),
				primary_action(values) {
					dlg.hide();
					const params = { only_active: values.only_active ? "1" : "0" };
					if (values.pos_profile) {
						params.pos_profile = values.pos_profile;
					}
					downloadByParams(params);
				},
			});
			dlg.show();
		});
	},
};

from django.urls import path
from . import invoice, mis, views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("dashboard/", views.dashboard, name="dashboard"),

    path("open/", views.quick_open, name="quick_open"),
    path("open/suggest/", views.quick_open_suggest, name="quick_open_suggest"),

    # --- TRIPS ---
    path("trips/", views.trip_list, name="trip_list"),
    path("trips/export/", views.trips_excel, name="trips_excel"),
    path("trips/export/pdf/", views.trips_pdf, name="trips_pdf"),
    path("trips/add/", views.trip_add, name="trip_add"),
    path("trips/edit/<int:trip_id>/", views.trip_edit, name="trip_edit"),
    path("trips/delete/<int:trip_id>/", views.trip_delete, name="trip_delete"),

    # --- REPORTS ---
    path("reports/mis/", mis.mis_report, name="mis_report"),
    path("reports/mis/excel/", mis.mis_excel, name="mis_excel"),
    path("reports/mis/pdf/", mis.mis_pdf, name="mis_pdf"),
    path("reports/rental-mis/", mis.rental_mis_report, name="rental_mis_report"),
    path("reports/rental-mis/excel/", mis.rental_mis_excel, name="rental_mis_excel"),
    path("reports/rental-mis/trip/<int:trip_id>/expenses/", mis.rental_trip_expense_update, name="rental_trip_expense_update"),
    path("reports/invoice/", invoice.invoice_select, name="invoice_select"),
    path("reports/invoice/trip/<int:trip_id>/rate/", invoice.invoice_trip_rate, name="invoice_trip_rate"),
    path("reports/invoice/pdf/", invoice.invoice_generate_pdf, name="invoice_generate_pdf"),
    path("reports/invoice/status/", invoice.invoice_status, name="invoice_status"),
    path("reports/invoice/cancel/", invoice.invoice_cancel, name="invoice_cancel"),
    path("reports/invoice/pending/", invoice.invoice_pending, name="invoice_pending"),
    path("reports/invoice/status/excel/", invoice.invoice_status_excel, name="invoice_status_excel"),
    path("reports/invoice/status/<int:invoice_id>/update/", invoice.invoice_status_update, name="invoice_status_update"),
    path("reports/invoice/status/<int:invoice_id>/payment/", invoice.invoice_payment_update, name="invoice_payment_update"),
    path("reports/invoice/<int:invoice_id>/download/", invoice.invoice_redownload, name="invoice_redownload"),

    # --- JOBS ---
    path("jobs/", views.job_list, name="job_list"),
    path("jobs/completed/", views.completed_job_list, name="completed_job_list"),
    path("jobs/add/", views.job_add, name="job_add"),
    path("jobs/edit/<int:job_id>/", views.job_edit, name="job_edit"),
    path("jobs/delete/<int:job_id>/", views.job_delete, name="job_delete"),
    path("jobs/complete/<int:job_id>/", views.job_complete, name="job_complete"),
    path("jobs/update-status/<int:job_id>/", views.job_update_status, name="job_update_status"),
    # Job ke andar ki saari trips dekhne ke liye (Optional par behtar hai)
    path("jobs/<int:job_id>/view-trips/", views.job_view_trips, name="job_view_trips"),

    # --- MAINTENANCE (WORKSHOP) ---
    path("maintenance/", views.maintenance_list, name="maintenance_list"),
    path("maintenance/add/", views.maintenance_add, name="maintenance_add"),
    path("maintenance/edit/<int:job_id>/", views.maintenance_edit, name="maintenance_edit"),
    path("maintenance/delete/<int:job_id>/", views.maintenance_delete, name="maintenance_delete"),

    # --- PARTS INVENTORY (WORKSHOP) ---
    path("maintenance/parts/", views.parts_inventory_list, name="parts_inventory_list"),
    path("maintenance/parts/add/", views.parts_inventory_add, name="parts_inventory_add"),
    path("maintenance/parts/edit/<int:part_id>/", views.parts_inventory_edit, name="parts_inventory_edit"),
    path("maintenance/parts/delete/<int:part_id>/", views.parts_inventory_delete, name="parts_inventory_delete"),

    # --- PDF GENERATION (UPDATED) ---
    # Purana Trip PDF band, ab Job-based Invoice chalayenge
    path("jobs/invoice/<int:job_id>/", views.job_invoice_pdf, name="job_invoice_pdf"),
]

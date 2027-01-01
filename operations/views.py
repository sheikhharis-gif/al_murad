import datetime as dt
from django.conf import settings
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Prefetch, Q, Sum
from django.db.models import CharField
from django.db.models.functions import Cast, TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.template.loader import get_template
from xhtml2pdf import pisa

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from django.contrib import messages
from django.db import transaction
from .forms import JobForm, TripForm, TripFormSet, JobExpenseForm, JobFuelEntryFormSet
from .models import Job, Trip, JobExpense, JobFuelEntry

from masters.models import (
    City,
    Client,
    ClientRate,
    Staff,
    Expense,
    Route,
    Vendor,
    Vehicle,
    MaintenanceJob,
    PartsInventory,
)
from masters.forms import MaintenanceJobForm, MaintenancePartFormSet, PartsInventoryForm

# ================= DASHBOARD =================
@login_required
def dashboard(request):
    # --- LOGIC FOR EXPIRY ALERTS ---
    today = dt.date.today()
    warning_limit = today + dt.timedelta(days=15)

    # Woh gaariyan nikaalo jinka koi bhi permit 15 din mein expire ho raha ho
    critical_vehicles = Vehicle.objects.filter(
        Q(sindh_permit_expiry__lte=warning_limit) |
        Q(punjab_permit_expiry__lte=warning_limit) |
        Q(kpk_permit_expiry__lte=warning_limit) |
        Q(balochistan_permit_expiry__lte=warning_limit) |
        Q(fitness_expiry_sindh__lte=warning_limit) |
        Q(fitness_expiry_punjab__lte=warning_limit) |
        Q(fitness_expiry_kpk__lte=warning_limit) |
        Q(fitness_expiry_balochistan__lte=warning_limit)
    ).distinct()

    # Baqi calculations
    total_trips = Trip.objects.count()
    total_vehicles = Vehicle.objects.count()
    total_staff = Staff.objects.count()
    completed_jobs_count = Job.objects.filter(status="completed").count()
    on_process_jobs_count = Job.objects.filter(status__in=["in_progress", "returning"]).count()
    total_freight = Trip.objects.aggregate(total=Sum("freight"))["total"] or 0
    total_expense = Expense.objects.aggregate(total=Sum("total_expense"))["total"] or 0
    profit = total_freight - Decimal(total_expense)

    upcoming_maintenance = MaintenanceJob.objects.exclude(status="COMPLETED").order_by("-date")[:8]

    six_months_ago = today - dt.timedelta(days=180)
    monthly_trips = (
        Trip.objects.filter(trip_date__gte=six_months_ago)
        .annotate(month=TruncMonth("trip_date"))
        .values("month")
        .annotate(count=Count("id"))
        .order_by("month")
    )
    chart_labels = [entry["month"].strftime("%b %Y") for entry in monthly_trips]
    chart_trips = [entry["count"] for entry in monthly_trips]

    amg_sheets = []
    selected_sheet = request.GET.get("sheet", "")
    amg_headers = []
    amg_rows = []
    amg_row_count = 0
    amg_column_count = 0
    amg_error = None

    workbook_path = Path(__file__).resolve().parent.parent / "AMG.xlsx"
    if workbook_path.exists():
        try:
            workbook = load_workbook(workbook_path, data_only=True)
            amg_sheets = workbook.sheetnames
            if selected_sheet not in amg_sheets:
                selected_sheet = amg_sheets[0] if amg_sheets else ""
            if selected_sheet:
                worksheet = workbook[selected_sheet]
                raw_rows = list(worksheet.iter_rows(values_only=True))
                if raw_rows:
                    amg_headers = [
                        str(cell).replace("\n", " ").strip() if cell is not None else ""
                        for cell in raw_rows[0]
                    ]
                    for row in raw_rows[1:]:
                        if not any(cell is not None and str(cell).strip() for cell in row):
                            continue
                        amg_rows.append([_normalize_amg_cell(cell) for cell in row])
                    amg_row_count = len(amg_rows)
                    amg_column_count = len(amg_headers)
        except Exception as exc:
            amg_error = str(exc)
    else:
        amg_error = "AMG.xlsx file not found in project root."

    context = {
        "critical_vehicles": critical_vehicles,
        "today": today,
        "warning_date": warning_limit,
        "total_trips": total_trips,
        "total_vehicles": total_vehicles,
        "total_staff": total_staff,
        "completed_jobs_count": completed_jobs_count,
        "on_process_jobs_count": on_process_jobs_count,
        "total_freight": total_freight,
        "total_expense": total_expense,
        "profit": profit,
        "upcoming_maintenance": upcoming_maintenance,
        "chart_labels": json.dumps(chart_labels),
        "chart_trips": json.dumps(chart_trips),
        "amg_sheets": amg_sheets,
        "selected_sheet": selected_sheet,
        "amg_headers": amg_headers,
        "amg_rows": amg_rows,
        "amg_row_count": amg_row_count,
        "amg_column_count": amg_column_count,
        "amg_error": amg_error,
    }
    return render(request, "dashboard.html", context)


def _normalize_amg_cell(value):
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, dt.date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, dt.time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value

# ================= JOBS =================
JOB_SORT_FIELDS = {
    "job_number": "Job Number",
    "job_date": "Job Date",
    "vehicle__vehicle_number": "Vehicle Number",
    "status": "Status",
}

def job_list(request):
    sort_by = request.GET.get("sort_by", "job_date")
    order = request.GET.get("order", "desc")
    fleet_mode = request.GET.get("fleet_mode", "all")
    if sort_by not in JOB_SORT_FIELDS:
        sort_by = "job_date"
    if order not in ("asc", "desc"):
        order = "desc"
    if fleet_mode not in ("OWN", "RENTAL"):
        fleet_mode = "all"
    order_field = sort_by if order == "asc" else f"-{sort_by}"

    # Keep all voyages in the selected fleet available for instant search.
    search_trips = Trip.objects.select_related("vehicle").only("job_id", "vehicle_id", "vehicle__vehicle_number")
    jobs = (Job.objects.exclude(status="completed").order_by(order_field)
            .select_related("vehicle", "rental_supplier")
            .prefetch_related(Prefetch("trips", queryset=search_trips, to_attr="search_trips")))
    if fleet_mode == "RENTAL":
        jobs = jobs.filter(Q(vehicle__vehicle_mode="RENTAL") | Q(rental_pool=True))
    elif fleet_mode == "OWN":
        jobs = jobs.filter(vehicle__vehicle_mode="OWN")
    return render(request, "operations/job_list.html", {
        "jobs": jobs,
        "sort_fields": JOB_SORT_FIELDS,
        "sort_by": sort_by,
        "order": order,
        "fleet_mode": fleet_mode,
        "search_query": request.GET.get("q", "")[:100],
    })

def completed_job_list(request):
    jobs = Job.objects.filter(status="completed").order_by("-completion_date")
    return render(request, "operations/completed_job_list.html", {"jobs": jobs})

def job_complete(request, job_id):
    job = get_object_or_404(Job, job_number=job_id)
    job.status = "completed"
    job.save()
    return redirect("job_list")

def job_update_status(request, job_id):
    job = get_object_or_404(Job, job_number=job_id)
    new_status = request.POST.get("status")
    valid_statuses = dict(Job.STATUS_CHOICES)
    if request.method == "POST" and new_status in valid_statuses:
        job.status = new_status
        job.save()
    if job.status == "completed":
        return redirect("completed_job_list")
    return redirect("job_list")

def job_add(request):
    form = JobForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if form.instance.rental_pool:
            # One monthly rental job per supplier per month - reuse it if it's still open.
            supplier, month = form.cleaned_data["rental_supplier"], form.cleaned_data["rental_month"]
            open_job = (Job.objects.filter(rental_pool=True, rental_supplier=supplier, rental_month=month)
                        .exclude(status__in=["completed", "cancelled"]).order_by("-job_number").first())
            if open_job:
                messages.info(request, f"{supplier} already has an open rental Job #{open_job.job_code} for "
                                       f"{month:%b-%Y} - continuing that job.")
                return redirect("job_edit", job_id=open_job.job_number)
            job = form.save()
            request.session["copy_numbers"] = [{"label": "Job #", "numbers": [job.job_code]}]
            messages.success(request, f"Rental Job #{job.job_code} created for {supplier} ({month:%b-%Y}) - "
                                      "add each trip with its vehicle #.")
            return redirect(reverse("job_edit", kwargs={"job_id": job.job_number}) + "?focus=trip-date")
        vehicle = form.cleaned_data.get("vehicle")
        if vehicle:
            open_job = (
                Job.objects.filter(vehicle=vehicle)
                .exclude(status__in=["completed", "cancelled"])
                .order_by("-job_number")
                .first()
            )
            if open_job:
                messages.info(request, f"{vehicle.vehicle_number} already has an open Job #{open_job.job_code} - continuing that job.")
                return redirect("job_edit", job_id=open_job.job_number)
        job = form.save()
        request.session["copy_numbers"] = [{"label": "Job #", "numbers": [job.job_code]}]
        if vehicle:
            messages.success(request, f"Job #{job.job_code} created - now add its trips, expenses and fuel entries.")
        else:
            messages.success(request, f"Job #{job.job_code} created - add each trip with its own Vehicle # below.")
        return redirect(reverse("job_edit", kwargs={"job_id": job.job_number}) + "?focus=trip-date")
    return render(request, "operations/job_form.html", {"form": form})


def _client_routes_json():
    """Distinct routes configured in Client Rates, including legacy/general rates."""
    routes = {}
    for client_id, route_id in ClientRate.objects.order_by().values_list("client_id", "route_id").distinct():
        routes.setdefault(str(client_id), []).append(str(route_id))
    return json.dumps(routes)


def _rate_tonnages_json():
    """Every tonnage that has a Client Rate, as [client, sub-category, route, vehicle type, tons] rows -
    the Job Sheet uses it to offer a trip's Weight (Tons) as a dropdown of the rated tonnages."""
    rows = set()
    for client_id, sub_id, route_id, vt_id, weight in ClientRate.objects.exclude(weight_tons__isnull=True).values_list(
            "client_id", "sub_category_id", "route_id", "vehicle_type_id", "weight_tons"):
        rows.add((client_id, sub_id, route_id, vt_id, format(weight.normalize(), "f")))
    return json.dumps(sorted(rows, key=lambda r: (r[0], r[2], float(r[4]))))


def _rate_costs_json():
    """Rate history used to show the exact trip charge before a trip is saved."""
    rows = []
    for client_id, sub_id, route_id, vehicle_type_id, weight, effective_date, amount, rate_id in (
        ClientRate.objects.exclude(weight_tons__isnull=True).exclude(vehicle_type__isnull=True)
        .order_by("effective_date", "id")
        .values_list("client_id", "sub_category_id", "route_id", "vehicle_type_id", "weight_tons",
                     "effective_date", "updated_trip_cost", "id")
    ):
        rows.append((str(client_id), str(sub_id or ""), str(route_id), str(vehicle_type_id),
                     format(weight.normalize(), "f"), effective_date.isoformat(), str(amount), rate_id))
    return json.dumps(rows)


def _fuel_prices_json():
    """Supplier fuel price history, so a Fuel entry's price can be filled in from supplier + product + date."""
    from masters.models import VendorFuelPrice
    rows = [[str(v), str(p), d.isoformat(), str(price)]
            for v, p, d, price in VendorFuelPrice.objects.order_by("effective_date", "id")
            .values_list("vendor_id", "product_id", "effective_date", "fuel_price")]
    return json.dumps(rows)


# ================= JOB SHEET (the full multi-section page: header + trips + expense + fuel) =================
def job_edit(request, job_id):
    job = get_object_or_404(Job, job_number=job_id)
    expense, _ = JobExpense.objects.get_or_create(job=job)
    is_rental = job.is_rental
    draft_key = f"trip_drafts_{job.pk}"

    if request.method == "POST":
        if "save_job" in request.POST:
            job_form = JobForm(request.POST, instance=job)
            if job_form.is_valid():
                job_form.save()
                messages.success(request, "Saved - job details updated.")
            else:
                messages.error(request, "Could not update job details - check the highlighted field(s).")
            return redirect("job_edit", job_id=job.job_number)

        if "save_trips" in request.POST:
            trip_formset = TripFormSet(request.POST, instance=job, prefix="trips", allow_incomplete_drafts=True)
            if trip_formset.is_valid():
                drafts = trip_formset.pending_draft_initials()
                before = set(job.trips.values_list("pk", flat=True))
                with transaction.atomic():
                    saved = trip_formset.save()
                if saved or trip_formset.deleted_objects:
                    messages.success(request, "Saved - trips updated.")
                else:
                    messages.info(request, "No complete changed trips to save yet.")
                if drafts:
                    # Hold only the operator's own submitted new rows temporarily
                    # through this job's redirect. They are not saved trip records.
                    request.session[draft_key] = drafts
                    substantive = [d for d in drafts if any(d.get(f) for f in
                                  ("client", "route", "bilty_number", "weight", "remarks", "stopover_city",
                                   "rental_vehicle_number", "empty_trip", "extra_stopover_cities"))]
                    if substantive:
                        messages.info(request, "Incomplete new rows remain unsaved below. Fill them when ready.")
                else:
                    request.session.pop(draft_key, None)
                # Trips created by this save: their Trip #s are shown in a pop-up to copy.
                new_nos = list(job.trips.exclude(pk__in=before).order_by("pk").values_list("trip_no", flat=True))
                if new_nos:
                    request.session["copy_numbers"] = [{"label": "Trip #", "numbers": new_nos}]
                # Saved from a trip's own Save button -> come back to that trip
                url = reverse("job_edit", kwargs={"job_id": job.job_number})
                # Always return to the Trips section after saving.  This keeps
                # the next-trip form visible regardless of how many trips the
                # job already contains; Job Summary is never an implicit stop.
                return redirect(url + "#trips-section")
            # Re-show the page with the submitted values and the errors on each
            # trip (redirecting here used to throw the errors away, so a failed
            # save looked like nothing happened).
            messages.error(request, "Trips NOT saved - fix the field(s) marked in red below.")
            return render(request, "operations/job_sheet.html", {
                "job": job,
                "job_form": JobForm(instance=job),
                "trip_formset": trip_formset,
                "expense_form": JobExpenseForm(instance=expense, rental=is_rental, pool=job.rental_pool),
                "fuel_formset": JobFuelEntryFormSet(instance=job, prefix="fuel"),
                "client_routes_json": _client_routes_json(),
                "rate_tonnages_json": _rate_tonnages_json(),
                "rate_costs_json": _rate_costs_json(),
                "fuel_prices_json": _fuel_prices_json(),
                "focus_trip_section": True,
            })

        if "save_expense" in request.POST:
            expense_form = JobExpenseForm(request.POST, instance=expense, rental=is_rental, pool=job.rental_pool)
            if expense_form.is_valid():
                expense_form.save()
                messages.success(request, "Saved - expense updated.")
            else:
                messages.error(request, "Could not save expense breakdown - check the highlighted field(s).")
            return redirect("job_edit", job_id=job.job_number)

        if "save_fuel" in request.POST:
            fuel_formset = JobFuelEntryFormSet(request.POST, instance=job, prefix="fuel")
            if fuel_formset.is_valid():
                fuel_formset.save()
                messages.success(request, "Saved - fuel entries updated.")
            else:
                messages.error(request, "Could not save fuel entries - check the highlighted field(s).")
            return redirect("job_edit", job_id=job.job_number)

    job_form = JobForm(instance=job)
    drafts = request.session.pop(draft_key, []) if request.method == "GET" else []
    trip_formset = TripFormSet(instance=job, prefix="trips", lock_existing=True, initial=drafts)
    if drafts:
        # Retain the same number of unfinished rows rather than growing them
        # after every save. Form construction is lazy until the template renders.
        trip_formset.extra = max(1, len(drafts))
    expense_form = JobExpenseForm(instance=expense, rental=is_rental, pool=job.rental_pool)
    fuel_formset = JobFuelEntryFormSet(instance=job, prefix="fuel")

    return render(request, "operations/job_sheet.html", {
        "job": job,
        "job_form": job_form,
        "trip_formset": trip_formset,
        "expense_form": expense_form,
        "fuel_formset": fuel_formset,
        "client_routes_json": _client_routes_json(),
                "rate_tonnages_json": _rate_tonnages_json(),
        "rate_costs_json": _rate_costs_json(),
                "fuel_prices_json": _fuel_prices_json(),
        "focus_trip_date": request.GET.get("focus") == "trip-date",
    })

def job_delete(request, job_id):
    # ERROR FIX: id=job_id ko job_number=job_id kar diya
    job = get_object_or_404(Job, job_number=job_id)
    job.delete()
    return redirect("job_list")

# ================= TRIPS =================

def _get_report_context(request):
    # Defaults to "all" (not "own") - since rental-vehicle jobs became a real
    # thing, defaulting to OWN-only silently hid rental trips from a report
    # whose whole point is to show all operational data at a glance.
    report = request.GET.get("report", "all")
    selected_client = request.GET.get("client")
    selected_job = request.GET.get("job")
    selected_vehicle = request.GET.get("vehicle")
    selected_route = request.GET.get("route")
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    trips = Trip.objects.all().select_related("job", "client", "vehicle__driver", "route").order_by("-trip_date")

    # Primary Mode filter
    if report == "own":
        trips = trips.filter(vehicle__vehicle_mode="OWN")
        report_label = "OWN Trips"
    else:
        report_label = "All Trips"

    # Multi-criteria refinement
    if selected_client:
        trips = trips.filter(client_id=selected_client)
        report_label = f"Filtered Trips - Client"
    if selected_job:
        trips = trips.filter(job_id=selected_job)
        report_label = f"Filtered Trips - Job #{selected_job}"
    if selected_vehicle:
        trips = trips.filter(vehicle_id=selected_vehicle)
        report_label = f"Filtered Trips - Vehicle"
    if selected_route:
        trips = trips.filter(route_id=selected_route)
        report_label = f"Filtered Trips - Route"
    if start_date:
        trips = trips.filter(trip_date__gte=start_date)
    if end_date:
        trips = trips.filter(trip_date__lte=end_date)

    return {
        "trips": trips,
        "report": report,
        "report_label": report_label,
        "selected_client": selected_client,
        "selected_job": selected_job,
        "selected_vehicle": selected_vehicle,
        "selected_route": selected_route,
        "start_date": start_date,
        "end_date": end_date,
    }


def trip_list(request):
    report_context = _get_report_context(request)
    trips = report_context["trips"]
    
    # Financial & Operational Metrics
    total_freight = trips.aggregate(total=Sum("freight"))["total"] or 0
    
    trip_ids = trips.values_list('id', flat=True)
    expenses_aggregates = Expense.objects.filter(trip_id__in=trip_ids).aggregate(
        total_exp=Sum('total_expense'),
        total_liters=Sum('fuel_liter')
    )
    total_expense = expenses_aggregates['total_exp'] or 0
    total_liters = expenses_aggregates['total_liters'] or 0
    net_profit = Decimal(str(total_freight)) - Decimal(str(total_expense))
    pl_percentage = (net_profit / Decimal(str(total_freight)) * 100) if total_freight > 0 else 0

    # Per-trip Total = Freight - that trip's own expenses
    expense_by_trip = {
        row["trip_id"]: row["total"]
        for row in Expense.objects.filter(trip_id__in=trip_ids)
        .values("trip_id")
        .annotate(total=Sum("total_expense"))
    }
    for t in trips:
        t.net_total = t.freight - Decimal(str(expense_by_trip.get(t.id, 0)))

    clients = Client.objects.filter(is_active=True).order_by("name")
    jobs = Job.objects.all().order_by("-job_date")
    vehicles = Vehicle.objects.all().order_by("vehicle_number")
    routes = Route.objects.all().order_by("route_code")

    context = {
        "trips": trips,
        "total_freight": total_freight,
        "total_expense": total_expense,
        "total_liters": total_liters,
        "net_profit": net_profit,
        "pl_percentage": pl_percentage,
        "clients": clients,
        "jobs": jobs,
        "vehicles": vehicles,
        "routes": routes,
        **report_context,
    }
    return render(request, "operations/trip_list.html", context)


@login_required
def trips_excel(request):
    report_context = _get_report_context(request)
    trips = list(report_context["trips"].order_by("trip_date"))

    wb = Workbook()
    ws = wb.active
    ws.title = "Trip Sheet Own"

    def set_cell(row, col, value, bold=False, align='left'):
        cell = ws.cell(row=row, column=col, value=value)
        if bold:
            cell.font = Font(bold=True)
        if align:
            cell.alignment = Alignment(horizontal=align)
        return cell

    ws.merge_cells('C2:H2')
    set_cell(2, 3, 'Trip Sheet Own', bold=True, align='center')

    set_cell(6, 3, 'Job #', bold=True)
    set_cell(6, 5, 'Vehicle Number', bold=True)
    set_cell(6, 7, 'Driver 1 Name', bold=True)
    set_cell(7, 7, 'Driver 2 Name', bold=True)
    set_cell(9, 3, 'Meter Out', bold=True)
    set_cell(9, 5, 'Meter In', bold=True)
    set_cell(9, 7, 'KMs', bold=True)
    set_cell(10, 7, 'Fuel in Liters', bold=True)
    set_cell(11, 7, 'Fuel Average', bold=True)
    set_cell(27, 3, 'Expense', bold=True)
    set_cell(28, 3, 'Toll Tax', bold=True)
    set_cell(29, 3, 'Incentive', bold=True)
    set_cell(30, 3, 'Food', bold=True)
    set_cell(31, 3, 'Police', bold=True)
    set_cell(32, 3, 'Card', bold=True)
    set_cell(33, 3, 'Maintenance', bold=True)
    set_cell(34, 3, 'Other', bold=True)
    set_cell(35, 3, 'Rental', bold=True)
    set_cell(36, 3, 'Detention', bold=True)
    set_cell(37, 3, 'Total', bold=True)
    set_cell(39, 3, 'Fuel', bold=True)
    set_cell(40, 3, 'Date', bold=True)
    set_cell(40, 4, 'Pump Name', bold=True)
    set_cell(40, 5, 'Slip #', bold=True)
    set_cell(40, 6, 'Fuel In Liters', bold=True)
    set_cell(40, 7, 'Fuel Rate', bold=True)
    set_cell(40, 8, 'Amount', bold=True)

    if trips:
        first_trip = trips[0]
        set_cell(6, 4, first_trip.job.job_number)
        set_cell(6, 6, first_trip.vehicle.vehicle_number)
        set_cell(6, 8, first_trip.vehicle.driver.name if first_trip.vehicle.driver else '')
        set_cell(7, 8, '')

    for idx in range(3):
        label_col = 3 + idx * 2
        value_col = label_col + 1
        if idx < len(trips):
            trip = trips[idx]
            set_cell(13, label_col, 'Trip #', bold=True)
            set_cell(13, value_col, trip.trip_no)
            set_cell(14, label_col, 'Bilty #', bold=True)
            set_cell(14, value_col, trip.bilty_number)
            set_cell(15, label_col, 'Client', bold=True)
            set_cell(15, value_col, trip.client.name if trip.client_id else "Empty Trip")
            set_cell(16, label_col, 'Route', bold=True)
            set_cell(16, value_col, str(trip.route))
            set_cell(18, label_col, 'Freight', bold=True)
            set_cell(18, value_col, float(trip.freight))
            set_cell(19, label_col, 'Additional Charges', bold=True)
            set_cell(19, value_col, float(trip.additional_charges))
            set_cell(20, label_col, 'Additional Stop', bold=True)
            set_cell(20, value_col, float(trip.stopover_charges))
            set_cell(21, label_col, 'Total Freight', bold=True)
            set_cell(21, value_col, float(trip.freight))
            set_cell(23, label_col, 'Departure Date', bold=True)
            set_cell(23, value_col, trip.trip_date)
            set_cell(24, label_col, 'Arrival Date', bold=True)
            set_cell(24, value_col, trip.trip_date)
            set_cell(25, label_col, 'Delivery', bold=True)
            set_cell(25, value_col, trip.trip_date)
        else:
            set_cell(13, label_col, 'Trip #', bold=True)
            set_cell(14, label_col, 'Bilty #', bold=True)
            set_cell(15, label_col, 'Client', bold=True)
            set_cell(16, label_col, 'Route', bold=True)
            set_cell(18, label_col, 'Freight', bold=True)
            set_cell(19, label_col, 'Detention', bold=True)
            set_cell(20, label_col, 'Additional Stop', bold=True)
            set_cell(21, label_col, 'Total Freight', bold=True)
            set_cell(23, label_col, 'Departure Date', bold=True)
            set_cell(24, label_col, 'Arrival Date', bold=True)
            set_cell(25, label_col, 'Delivery', bold=True)

    for column in range(3, 9):
        ws.column_dimensions[get_column_letter(column)].width = 18

    for row in range(1, 51):
        ws.row_dimensions[row].height = 18
    ws.row_dimensions[1].height = 45

    logo_path = Path(__file__).resolve().parent.parent / "static" / settings.BRAND["logo"]
    if logo_path.exists():
        try:
            logo_image = XLImage(str(logo_path))
            logo_image.width = 170
            logo_image.height = 55
            ws.add_image(logo_image, 'A1')
            set_cell(2, 1, settings.BRAND['name'], bold=True)
        except Exception:
            pass

    ws.sheet_view.showGridLines = False

    set_cell(44, 5, 'Total', bold=True)
    set_cell(44, 6, 0)
    set_cell(44, 7, 'Total', bold=True)
    set_cell(44, 8, 0)
    set_cell(46, 7, 'Trip Expense', bold=True)
    set_cell(46, 8, 0)
    set_cell(47, 7, 'Fuel expense', bold=True)
    set_cell(47, 8, 0)
    set_cell(48, 7, 'Major Maintenance', bold=True)
    set_cell(48, 8, 0)
    set_cell(49, 7, 'Total Expenses', bold=True)
    set_cell(49, 8, 0)

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename="trip_sheet.xlsx"'
    wb.save(response)
    return response


@login_required
def trips_pdf(request):
    report_context = _get_report_context(request)
    trips = list(report_context["trips"].order_by("trip_date")[:3])

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=30,
        leftMargin=30,
        topMargin=30,
        bottomMargin=18,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "Title",
        parent=styles["Heading1"],
        fontSize=18,
        leading=22,
        spaceAfter=6,
    )
    normal = styles["Normal"]
    cell_style = ParagraphStyle(
        "Cell",
        parent=styles["BodyText"],
        fontSize=8,
        leading=10,
        spaceAfter=0,
        spaceBefore=0,
    )

    logo_path = Path(__file__).resolve().parent.parent / "static" / settings.BRAND["logo"]
    header_elements = []
    if logo_path.exists():
        try:
            logo = RLImage(str(logo_path), width=150, height=60)
            header_elements.append(logo)
        except Exception:
            pass

    company_para = Paragraph(
        f"<b>{settings.BRAND['name']}</b><br/>"
        "<font size=14>Trip Sheet Own</font><br/>"
        f"<font size=10>Generated on {dt.date.today().strftime('%d %b, %Y')}</font>",
        normal,
    )
    header_data = [[header_elements[0] if header_elements else "", company_para]]
    header_table = Table(header_data, colWidths=[160, 360])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "LEFT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    elements = [header_table, Spacer(1, 12)]

    if trips:
        first_trip = trips[0]
        info_data = [
            ["Job #", str(first_trip.job.job_number)],
            ["Vehicle Number", first_trip.vehicle.vehicle_number],
            ["Driver 1 Name", first_trip.vehicle.driver.name if first_trip.vehicle.driver else ""],
            ["Driver 2 Name", ""],
            ["Meter Out", ""],
            ["Meter In", ""],
            ["KMs", ""],
            ["Fuel in Liters", ""],
            ["Fuel Average", ""],
        ]
    else:
        info_data = [["No OWN trips found", ""]]

    info_table = Table(info_data, colWidths=[140, 320], hAlign="LEFT")
    info_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.grey),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.black),
        ])
    )
    elements.append(info_table)
    elements.append(Spacer(1, 14))

    trip_header = [
        "Trip #",
        "Bilty #",
        "Client",
        "Route",
        "Freight",
        "Addl. Charges",
        "Total Freight",
        "Date",
    ]
    trip_rows = [trip_header]

    for trip in trips:
        client_name = trip.client.name if trip.client else ""
        route_text = str(trip.route)
        trip_rows.append([
            Paragraph(str(trip.trip_no), cell_style),
            Paragraph(str(trip.bilty_number), cell_style),
            Paragraph(client_name, cell_style),
            Paragraph(route_text, cell_style),
            Paragraph(f"{trip.freight:.0f}", cell_style),
            Paragraph(f"{trip.additional_charges:.0f}", cell_style),
            Paragraph(f"{trip.freight:.0f}", cell_style),
            Paragraph(trip.trip_date.strftime("%d %b, %Y"), cell_style),
        ])

    trip_table = Table(trip_rows, repeatRows=1, colWidths=[35, 55, 150, 120, 45, 45, 50, 50])
    trip_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightblue),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("ALIGN", (0, 0), (-1, 0), "CENTER"),
            ("ALIGN", (0, 1), (1, -1), "LEFT"),
            ("ALIGN", (2, 1), (3, -1), "LEFT"),
            ("ALIGN", (4, 1), (7, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
            ("TOPPADDING", (0, 0), (-1, 0), 6),
        ])
    )
    elements.append(trip_table)

    doc.build(elements)
    pdf_value = buffer.getvalue()
    buffer.close()

    response = HttpResponse(pdf_value, content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="trip_sheet_own.pdf"'
    return response


def quick_open(request):
    """Navbar "Open Trip # / Job #" box - jumps straight to that trip (on its
    Job Sheet) or job's edit page."""
    kind = request.GET.get("type", "trip")
    raw = (request.GET.get("no") or "").strip().lstrip("#")
    back = request.META.get("HTTP_REFERER") or "dashboard"
    if not raw.isdigit():
        messages.error(request, "Enter a Trip # or Job # (numbers only).")
        return redirect(back)
    number = int(raw)
    if kind == "job":
        if Job.objects.filter(job_number=number).exists():
            return redirect("job_edit", job_id=number)
        messages.error(request, f"Job #{raw} not found.")
        return redirect(back)
    # Trip # mirrors the trip's own id (000022 -> 22)
    trip = Trip.objects.filter(pk=number).only("id", "job_id").first()
    if trip:
        return redirect(reverse("job_edit", kwargs={"job_id": trip.job_id}) + f"#trip-{trip.id}")
    messages.error(request, f"Trip #{raw} not found.")
    return redirect(back)


def _number_first(queryset, number_match, other_match, limit=10):
    """Number matches first, then vehicle/bilty matches, up to `limit`."""
    first = list(queryset.filter(number_match)[:limit])
    seen = {obj.pk for obj in first}
    rest = [obj for obj in queryset.filter(other_match).exclude(pk__in=seen)[:limit]]
    return (first + rest)[:limit]


def quick_open_suggest(request):
    """Live suggestions for the navbar Open box: matches on the number (partial,
    so "2" lists 000002, 000012, 000020...), vehicle number or bilty."""
    kind = request.GET.get("type", "trip")
    q = (request.GET.get("q") or "").strip().lstrip("#")
    results = []
    if q:
        if kind == "job":
            base = (Job.objects.select_related("vehicle")
                    .annotate(no=Cast("job_number", CharField()), trip_count=Count("trips"))
                    .order_by("-job_number"))
            jobs = _number_first(base, Q(no__contains=q.lstrip("0") or q), Q(vehicle__vehicle_number__icontains=q))
            for job in jobs:
                results.append({
                    "url": reverse("job_edit", kwargs={"job_id": job.job_number}),
                    "title": f"Job #{job.job_number} - {job.vehicle_label}",
                    "sub": f"{job.job_date:%d-%b-%y} | {job.get_status_display()} | {job.trip_count} trip(s)",
                })
        else:
            base = Trip.objects.select_related("vehicle", "client", "route").order_by("-id")
            trips = _number_first(base, Q(trip_no__contains=q),
                                  Q(vehicle__vehicle_number__icontains=q) | Q(bilty_number__icontains=q))
            for trip in trips:
                results.append({
                    "url": reverse("job_edit", kwargs={"job_id": trip.job_id}) + f"#trip-{trip.id}",
                    "title": f"Trip #{trip.trip_no} - {trip.vehicle.vehicle_number}",
                    "sub": f"Job #{trip.job_id} | {trip.client.name if trip.client_id else 'Empty Trip'} | {trip.route.route_code} | {trip.trip_date:%d-%b-%y}",
                })
    return JsonResponse({"results": results})


def trip_add(request):
    # Trips only make sense inside a Job (meter chaining, freight lookup,
    # shared expense/fuel log) - hand off to that Job's Job Sheet page,
    # where trips are added inline.
    job_id = request.GET.get("job")
    if job_id:
        return redirect("job_edit", job_id=job_id)
    messages.info(request, "Select (or create) a Job first, then add trips to it from its Job Sheet.")
    return redirect("job_list")

def trip_edit(request, trip_id):
    trip = get_object_or_404(Trip, id=trip_id)
    return redirect("job_edit", job_id=trip.job_id)

def trip_delete(request, trip_id):
    trip = get_object_or_404(Trip, id=trip_id)
    trip.delete()
    return redirect("trip_list")

# ================= MAINTENANCE (WORKSHOP) =================
def maintenance_list(request):
    records = MaintenanceJob.objects.select_related("vehicle").prefetch_related("parts_used")
    total_cost = records.aggregate(total=Sum("total_cost"))["total"] or 0
    unpaid_total = records.aggregate(total=Sum("unpaid_balance"))["total"] or 0
    pending_count = records.exclude(status="COMPLETED").count()
    return render(request, "maintenance/maintenance_list.html", {
        "records": records,
        "total_cost": total_cost,
        "unpaid_total": unpaid_total,
        "pending_count": pending_count,
    })


def maintenance_add(request):
    if request.method == "POST":
        form = MaintenanceJobForm(request.POST)
        # Validate the job AND its Parts Used rows before saving either - saving the job
        # first and only then finding the parts formset invalid used to leave a half-created,
        # invisible duplicate job behind on every retry (same bug as Add Supplier had).
        formset = MaintenancePartFormSet(request.POST, instance=form.instance)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                job = form.save()
                formset.save()
            messages.success(request, "Maintenance job saved.")
            return redirect("maintenance_list")
        messages.error(request, "Maintenance job NOT saved - fix the highlighted field(s) below.")
    else:
        form = MaintenanceJobForm()
        formset = MaintenancePartFormSet()
    return render(request, "maintenance/maintenance_form.html", {"form": form, "formset": formset})


def maintenance_edit(request, job_id):
    job = get_object_or_404(MaintenanceJob, id=job_id)
    if request.method == "POST":
        form = MaintenanceJobForm(request.POST, instance=job)
        formset = MaintenancePartFormSet(request.POST, instance=job)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                form.save()
                formset.save()
            messages.success(request, "Maintenance job updated.")
            return redirect("maintenance_list")
        messages.error(request, "Maintenance job NOT saved - fix the highlighted field(s) below.")
    else:
        form = MaintenanceJobForm(instance=job)
        formset = MaintenancePartFormSet(instance=job)
    return render(request, "maintenance/maintenance_form.html", {"form": form, "formset": formset, "job": job})


def maintenance_delete(request, job_id):
    job = get_object_or_404(MaintenanceJob, id=job_id)
    job.delete()
    return redirect("maintenance_list")


# ================= WORKSHOP: PARTS INVENTORY =================
def parts_inventory_list(request):
    parts = PartsInventory.objects.all()
    reorder_count = sum(1 for p in parts if p.status == "REORDER")
    total_value = parts.aggregate(total=Sum("total_value"))["total"] or 0
    return render(request, "maintenance/parts_inventory_list.html", {
        "parts": parts,
        "reorder_count": reorder_count,
        "total_value": total_value,
    })


def parts_inventory_add(request):
    if request.method == "POST":
        form = PartsInventoryForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect("parts_inventory_list")
    else:
        form = PartsInventoryForm()
    return render(request, "maintenance/parts_inventory_form.html", {"form": form})


def parts_inventory_edit(request, part_id):
    part = get_object_or_404(PartsInventory, id=part_id)
    if request.method == "POST":
        form = PartsInventoryForm(request.POST, instance=part)
        if form.is_valid():
            form.save()
            return redirect("parts_inventory_list")
    else:
        form = PartsInventoryForm(instance=part)
    return render(request, "maintenance/parts_inventory_form.html", {"form": form, "part": part})


def parts_inventory_delete(request, part_id):
    part = get_object_or_404(PartsInventory, id=part_id)
    part.delete()
    return redirect("parts_inventory_list")


def job_view_trips(request, job_id):
    job = get_object_or_404(Job, job_number=job_id)
    trips = Trip.objects.filter(job=job).order_by("-trip_date")
    return render(request, "operations/trip_list.html", {"trips": trips, "job": job})

def job_invoice_pdf(request, job_id):
    # Job fetch karein (id ki bajaye job_number use karein jo primary key hai)
    job = get_object_or_404(Job, job_number=job_id)

    # Is job se linked saari trips fetch karein
    trips = list(job.trips.select_related("client", "route").order_by("trip_date"))
    for t in trips:
        # Trip.freight already includes the additional + stopover charges: show the plain freight apart from them
        t.extra_charges = (t.additional_charges or 0) + (t.stopover_charges or 0)
        t.base_freight = (t.freight or 0) - t.extra_charges
    fuel_rows = job.fuel_entries.select_related("supplier", "product").order_by("date")
    expense = getattr(job, "expense_breakdown", None)

    trip_expense_total = float(job.trip_expense)
    fuel_expense_total = float(job.fuel_expense)
    total_expenses = trip_expense_total + fuel_expense_total
    total_kms = float(job.running_kms) if job.running_kms is not None else 0
    fuel_average = job.fuel_avg_km_ltr or 0
    total_freight = float(job.total_freight)
    net_profit = float(job.trip_profit)
    nr_percent = job.tp_percent or 0

    context = {
        'job': job,
        'vehicle': job.vehicle,
        'trips': trips,
        'fuel_rows': fuel_rows,
        'expense': expense,
        'total_kms': total_kms,
        'fuel_liters': float(job.fuel_in_liters),
        'fuel_average': fuel_average,
        'trip_expense_total': trip_expense_total,
        'fuel_expense_total': fuel_expense_total,
        'total_expenses': total_expenses,
        'total_freight': total_freight,
        'net_profit': net_profit,
        'nr_percent': nr_percent,
        'invoice_date': date.today(),
    }

    template_path = 'operations/invoice_pdf.html'
    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Trip_Sheet_Job_{job_id}.pdf"'

    template = get_template(template_path)
    html = template.render({**context, "brand": settings.BRAND})

    pisa_status = pisa.CreatePDF(html, dest=response)

    if pisa_status.err:
        return HttpResponse('PDF banane mein masla hua', status=400)
    return response

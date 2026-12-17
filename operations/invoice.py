"""Invoicing > Generate Invoice / Invoices Status.

Pick a client's trips over a date range, tick which ones to bill, choose (and
drag into order) the columns the Trip Details page should carry, optionally
work out sales tax, and download the Sales Tax Invoice as a PDF or an Excel
file - page 1 the invoice itself, page 2 the trip details. Every one
generated is logged as a GeneratedInvoice (client, service provider, trips, columns in
order, tax settings, totals) so Invoices Status can list them, track a status
on each, and rebuild the same invoice again on demand - the file itself is
never stored."""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import CharField, Count, Prefetch, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from masters.models import DEFAULT_INVOICE_NOTES, City, Client, ClientSubCategory, Company, TaxSettings
from . import invoice_pdf, invoice_xlsx
from .models import GeneratedInvoice, Trip, pk_today

TRIP_RELATED = ("route__origin", "route__destination", "vehicle__vehicle_type", "vehicle_type",
                "rate_vehicle_type", "sub_category", "stopover_city")


def _trip_rate_category(trip):
    weight = trip.rate_weight if trip.rate_weight is not None else trip.weight
    vehicle_type = trip.rate_vehicle_type if trip.rate_vehicle_type_id else trip.vehicle_type
    if not vehicle_type and trip.vehicle_id:
        vehicle_type = trip.vehicle.vehicle_type
    if weight is None or not vehicle_type:
        return "Empty Trip" if trip.empty_trip else "Not Set"
    prefix = "" if trip.rate_vehicle_type_id and trip.rate_weight is not None else "Default - "
    return f"{prefix}{weight.normalize():f} Ton - {vehicle_type.name}"

# (key, label, value-from-trip, is a money column that gets totalled)
COLUMNS = [
    ("trip_no", "Trip #", lambda t: t.trip_no, False),
    ("trip_date", "Date", lambda t: t.trip_date, False),
    ("bilty_number", "Bilty #", lambda t: t.bilty_number, False),
    ("vehicle", "Vehicle #", lambda t: t.vehicle.vehicle_number, False),
    ("vehicle_type", "Vehicle Type", lambda t: str(t.vehicle_type or t.vehicle.vehicle_type or ""), False),
    ("rate_category", "Rate Category", _trip_rate_category, False),
    ("sub_category", "Sub-Category", lambda t: t.sub_category.name if t.sub_category_id else "", False),
    ("route", "Route", lambda t: t.route.route_code, False),
    ("weight", "Weight (Tons)", lambda t: t.weight, False),
    ("stopover_city", "Stopover City", lambda t: t.stopover_names, False),
    ("stopover_charges", "Stopover Charges", lambda t: t.stopover_charges, True),
    ("trip_charges", "Trip Charges", lambda t: t.freight - (t.additional_charges or 0) - (t.stopover_charges or 0), True),
    ("additional_charges", "Additional Charges", lambda t: t.additional_charges, True),
    ("total_freight", "Total Freight", lambda t: t.freight, True),
    ("remarks", "Remarks", lambda t: t.remarks, False),
]
DEFAULT_COLUMNS = ["trip_no", "trip_date", "bilty_number", "vehicle", "vehicle_type", "route", "weight",
                    "rate_category", "stopover_city", "stopover_charges", "trip_charges", "additional_charges", "total_freight"]

# Invoices Status: what its Sort by box offers.
INVOICE_SORT_FIELDS = {"created_at": "Date", "invoice_no": "Invoice #", "client__name": "Client",
                       "provider": "Service Provider", "status": "Status", "grand_total": "Grand Total"}
INVOICE_STATUS_FILTERS = [
    ("", "All Statuses"), ("DRAFT", "Generated (Draft)"), ("OVERDUE", "Over Due"),
    ("PAID", "Payment Received"), ("ST_DONE", "Sales Tax Submitted"),
    ("ST_PENDING", "Sales Tax Not Submitted"), ("CANCELLED", "Cancelled"),
]

# Full tax mode's jurisdictions (same keys as City.province) and the label
# each carries on the invoice, in the order the invoice lists them.
TAX_PROVINCES = [
    ("SINDH", "Sindh"), ("PUNJAB", "Punjab"), ("ICT", "ICT (Islamabad Capital Territory)"),
    ("KPK", "KPK (Khyber Pakhtoon Khuwa)"), ("BALOCHISTAN", "Balochistan"),
]
TAX_PROVINCE_LABELS = dict(TAX_PROVINCES)

BLUE = "1F4E79"


def _client_columns(client):
    """A client without Sub-Categories / Stopover Charges never sees those
    two ticks - there's nothing on their trips to invoice for."""
    cols = COLUMNS
    if not client.has_sub_categories:
        cols = [c for c in cols if c[0] != "sub_category"]
    if not client.has_stopover:
        cols = [c for c in cols if c[0] not in ("stopover_city", "stopover_charges")]
    return cols


def _d(value):
    try:
        return Decimal(str(value or 0))
    except InvalidOperation:
        return Decimal(0)


def _pct(rate):
    return format(_d(rate).normalize(), "f") + "%"


def _parse_date(text):
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _rate_category_options(trip):
    """The Client Rates (tons + vehicle type) a trip can be billed at: this client + route, the
    trip's sub-category rates (or the client's plain default ones). [(key 'tons|vtId', label)]"""
    from masters.models import ClientRate
    rates = ClientRate.objects.filter(client_id=trip.client_id, route_id=trip.route_id,
                                      weight_tons__isnull=False, vehicle_type__isnull=False)
    if trip.sub_category_id:
        rates = rates.filter(sub_category_id__in=[trip.sub_category_id, None])
    else:
        rates = rates.filter(sub_category_id__isnull=True)
    seen, out = set(), []
    for r in rates.select_related("vehicle_type").order_by("weight_tons", "vehicle_type__name"):
        tons = format(r.weight_tons.normalize(), "f")
        key = f"{tons}|{r.vehicle_type_id}"
        if key not in seen:
            seen.add(key)
            out.append((key, f"{tons} Ton - {r.vehicle_type.name}"))
    return out


@login_required
@require_http_methods(["GET", "POST"])
def invoice_trip_rate(request, trip_id):
    """Generate Invoice page: pick the Rate Category of a trip (GET lists the choices, POST saves one
    on the trip itself and re-prices it). A trip already on a live invoice is locked."""
    trip = get_object_or_404(Trip.objects.select_related("vehicle_type"), pk=trip_id, empty_trip=False)
    options = _rate_category_options(trip)
    current = (f"{format(trip.rate_weight.normalize(), 'f')}|{trip.rate_vehicle_type_id}"
               if trip.rate_vehicle_type_id and trip.rate_weight is not None else "")
    if request.method == "GET":
        return JsonResponse({"options": options, "current": current})
    if trip.pk in Trip.invoiced_ids():
        return JsonResponse({"error": "This trip is already on an invoice - cancel that invoice first."}, status=400)
    choice = request.POST.get("category", "")
    if choice:
        if choice not in dict(options):
            return JsonResponse({"error": "That rate does not exist for this client and route."}, status=400)
        tons, vt = choice.split("|")
        trip.rate_weight, trip.rate_vehicle_type_id = Decimal(tons), int(vt)
    else:
        trip.rate_weight = trip.rate_vehicle_type_id = None
    freight = trip.compute_freight()
    Trip.objects.filter(pk=trip.pk).update(rate_vehicle_type=trip.rate_vehicle_type_id,
                                           rate_weight=trip.rate_weight, freight=freight)
    extra = (trip.additional_charges or 0) + (trip.stopover_charges or 0)
    return JsonResponse({"current": choice, "total": str(freight),
                         "trip_charges": f"{_d(freight - extra):,.0f}", "total_freight": f"{_d(freight):,.0f}"})


@login_required
def invoice_select(request):
    client_id = request.GET.get("client") or ""
    start_date = _parse_date(request.GET.get("start_date") or "")
    end_date = _parse_date(request.GET.get("end_date") or "")
    sub_category = request.GET.get("sub_category") or ""
    requested_origin_ids = request.GET.getlist("origin_city")
    client = Client.objects.filter(pk=client_id).first() if client_id else None
    client_origin_ids = Trip.objects.filter(client=client).values_list(
        "route__origin_id", flat=True
    ).distinct() if client else []
    origin_cities = City.objects.filter(pk__in=client_origin_ids).order_by("code", "name")
    available_origin_ids = {str(city.pk) for city in origin_cities}
    selected_origin_city_ids = list(dict.fromkeys(
        city_id for city_id in requested_origin_ids if city_id in available_origin_ids
    ))
    selected_origin_cities = list(origin_cities.filter(pk__in=selected_origin_city_ids))
    trips = []
    hidden_invoiced = 0
    if client:
        trips = Trip.objects.filter(client=client).select_related(*TRIP_RELATED)
        # A client with Sub-Categories can be invoiced one sub-category at a time.
        if client.has_sub_categories and sub_category.isdigit():
            trips = trips.filter(sub_category_id=sub_category)
        if selected_origin_city_ids:
            trips = trips.filter(route__origin_id__in=selected_origin_city_ids)
        if start_date is not None:
            trips = trips.filter(trip_date__gte=start_date)
        if end_date is not None:
            trips = trips.filter(trip_date__lte=end_date)
        # Keep already-invoiced trips visible for reconciliation, but mark them
        # locked in the page so they cannot be submitted for a duplicate invoice.
        invoiced = Trip.invoiced_ids()
        trips = list(trips.order_by("trip_date", "id"))
        hidden_invoiced = sum(1 for t in trips if t.pk in invoiced)

    columns = _client_columns(client) if client else []
    valid_column_keys = {column[0] for column in columns}
    requested_columns = [key for key in (request.GET.get("invoice_columns_state") or "").split(",")
                         if key in valid_column_keys]
    requested_order = [key for key in (request.GET.get("invoice_column_order_state") or "").split(",")
                       if key in valid_column_keys]
    if requested_columns:
        request.session["invoice_columns"] = requested_columns
        request.session["invoice_column_order"] = requested_order or requested_columns
        request.session.modified = True
    saved_columns = request.session.get("invoice_columns") if client else None
    saved_order = request.session.get("invoice_column_order") if client else None
    if isinstance(saved_order, list):
        by_key = {column[0]: column for column in columns}
        ordered_keys = [key for key in saved_order if key in by_key]
        ordered_keys += [key for key in by_key if key not in ordered_keys]
        columns = [by_key[key] for key in ordered_keys]
    active_defaults = (
        [key for key in saved_columns if key in {column[0] for column in columns}]
        if isinstance(saved_columns, list) else DEFAULT_COLUMNS
    )
    trip_rows = []
    for t in trips:
        cells = []
        for key, _, fn, money in columns:
            value = fn(t)
            if money:
                cells.append((key, f"{_d(value):,.0f}", True))
            elif hasattr(value, "strftime"):
                cells.append((key, value.strftime("%d-%b-%y"), False))
            else:
                cells.append((key, str(value) if value not in (None, "") else "--", False))
        trip_rows.append({"id": t.id, "total": t.freight, "cells": cells, "invoiced": t.pk in invoiced})

    companies = Company.objects.filter(is_active=True).order_by("name")
    client_provider_id = None
    if client and client.billing_company:
        match = companies.filter(name__iexact=client.billing_company).first()
        if match:
            client_provider_id = match.pk

    return render(request, "operations/invoice_select.html", {
        "clients": Client.objects.order_by("name"),
        "companies": companies,
        "client": client,
        "client_provider_id": client_provider_id,
        "start_date": start_date.isoformat() if start_date else "",
        "end_date": end_date.isoformat() if end_date else "",
        "sub_category": sub_category,
        "selected_origin_city_ids": selected_origin_city_ids,
        "selected_origin_cities": selected_origin_cities,
        "origin_cities": origin_cities,
        # every client's sub-categories; the page shows the chosen client's (if it has them on)
        "sub_categories": ClientSubCategory.objects.filter(client__has_sub_categories=True).order_by("name"),
        "trip_rows": trip_rows,
        "columns": columns,
        "default_columns": active_defaults,
        "hidden_invoiced": hidden_invoiced,
        "tax_provinces": TAX_PROVINCES,
        "tax_settings": TaxSettings.current(),
    })


def _tax_inputs(post):
    """Tax card fields: On/Off, Full/Partial and the 5 jurisdiction rate
    boxes (used by both modes). The boxes come pre-filled from the Tax menu
    but are editable per invoice, so what's typed here wins; a blank box falls
    back to the saved default. The rates that applied are returned as a
    snapshot to store on the invoice, so a redownload never changes if the Tax
    menu is edited later."""
    enabled = post.get("tax_enabled") == "on"
    mode = post.get("tax_mode") if post.get("tax_mode") in ("FULL", "PARTIAL") else ""
    if not enabled or not mode:
        return False, "", {}
    cfg = TaxSettings.current()

    def rate(field, default):
        raw = (post.get(field) or "").strip()
        if raw == "":
            return _d(default)
        return min(max(_d(raw), Decimal(0)), Decimal(100))

    rates = {code: rate(f"tax_{code.lower()}", getattr(cfg, f"{code.lower()}_percent")) for code, _ in TAX_PROVINCES}
    return True, mode, {k: str(v) for k, v in rates.items()}


def _compute_tax(trips, tax_enabled, tax_mode, tax_rates, breakdown_by="city"):
    """Returns (subtotal, tax_amount, breakdown) where breakdown is a list of
    (label, rate%, taxable base, tax amount) rows for the invoice's tax table.

    Full: a trip's whole amount uses its origin city's override, falling back
    to the origin province rate. Partial: split each trip 50/50 and use the
    city/province rate at each end. The printed breakdown is city-wise; callers
    can request province totals for Invoices Status."""
    subtotal = sum((_d(t.freight) for t in trips), Decimal(0))
    if not tax_enabled:
        return subtotal, Decimal(0), []

    rates = {k: _d(v) for k, v in tax_rates.items()}

    # Tax charged in ONE province only: the whole invoice amount is taxed there,
    # whichever cities the trips start or end in, and no other province / city
    # appears on the invoice at all.
    taxed = [code for code, _ in TAX_PROVINCES if rates.get(code, Decimal(0)) > 0]
    if len(taxed) == 1:
        code = taxed[0]
        rate = rates[code]
        tax = (subtotal * rate / 100).quantize(Decimal("0.01"))
        label = TAX_PROVINCE_LABELS[code]
        if breakdown_by == "province":
            breakdown = [(lab, rate if c == code else Decimal(0), subtotal if c == code else Decimal(0),
                          tax if c == code else Decimal(0)) for c, lab in TAX_PROVINCES]
        else:
            breakdown = [(label, rate, subtotal, tax)]
        return subtotal, tax, breakdown

    city_bases = {}
    city_info = {}
    for t in trips:
        amount = _d(t.freight)
        if tax_mode == "FULL":
            parts = [(t.route.origin, amount)]
        else:
            origin_half = (amount / 2).quantize(Decimal("0.01"))
            parts = [(t.route.origin, origin_half), (t.route.destination, amount - origin_half)]
        for city, part in parts:
            province = city.province
            mapped = province in TAX_PROVINCE_LABELS
            rate = rates.get(province, Decimal(0))
            city_bases[city.pk] = city_bases.get(city.pk, Decimal(0)) + part
            city_info[city.pk] = (city, rate, mapped)

    city_rows = []
    province_rows = {}
    for city_id, base in city_bases.items():
        city, rate, mapped = city_info[city_id]
        tax = (base * rate / 100).quantize(Decimal("0.01")) if mapped else Decimal(0)
        province = city.province if city.province in TAX_PROVINCE_LABELS else ""
        province_label = TAX_PROVINCE_LABELS.get(province, "No Province Set")
        label = f"{city.name} ({province_label})"
        city_rows.append((label, rate if mapped else Decimal(0), base, tax))
        key = province or "UNMAPPED"
        if key not in province_rows:
            province_rows[key] = [Decimal(0), Decimal(0)]
        province_rows[key][0] += base
        province_rows[key][1] += tax

    tax_amount = sum((row[3] for row in city_rows), Decimal(0))
    if breakdown_by == "province":
        breakdown = []
        for code, label in TAX_PROVINCES:
            base, tax = province_rows.get(code, [Decimal(0), Decimal(0)])
            effective_rate = tax * 100 / base if base else Decimal(0)
            breakdown.append((label, effective_rate, base, tax))
        unmapped_base, unmapped_tax = province_rows.get("UNMAPPED", [Decimal(0), Decimal(0)])
        if unmapped_base:
            breakdown.append(("No Province Set", Decimal(0), unmapped_base, unmapped_tax))
    else:
        breakdown = sorted(city_rows, key=lambda row: row[0])
    return subtotal, tax_amount, breakdown


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _words_below_1000(n):
    parts = []
    if n >= 100:
        parts.append(f"{_ONES[n // 100]} Hundred")
        n %= 100
    if n >= 20:
        parts.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n:
        parts.append(_ONES[n])
    return " ".join(parts)


def amount_in_words(amount):
    """'Four Hundred Seventy-Six Thousand Two Hundred Ninety-Eight Rupees Only.'
    for the whole-rupee amount printed on the invoice (thousand / million
    grouping, matching the digits shown next to it)."""
    n = int(_d(amount).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
    if n == 0:
        return "Zero Rupees Only."
    parts = []
    for size, name in ((10**9, "Billion"), (10**6, "Million"), (1000, "Thousand"), (1, "")):
        chunk, n = divmod(n, size)
        if chunk:
            parts.append(f"{_words_below_1000(chunk)} {name}".strip())
    return " ".join(parts) + " Rupees Only."


def _billing_period(start, end):
    # Kept short so it fits its cell on one line: 01-30 Sep 2026 / 26 Aug - 26 Sep 2026.
    if start.year == end.year and start.month == end.month:
        return f"{start:%d}–{end:%d %b %Y}"
    if start.year == end.year:
        return f"{start:%d %b} – {end:%d %b %Y}"
    return f"{start:%d %b %Y} – {end:%d %b %Y}"


def _invoice_data(invoice, trips, cols):
    """Everything both the PDF and the Excel need, worked out once."""
    cfg = TaxSettings.current()
    inv_date = invoice.created_at.astimezone(ZoneInfo("Asia/Karachi")).date()
    start = invoice.period_start or (min(t.trip_date for t in trips) if trips else inv_date)
    end = invoice.period_end or (max(t.trip_date for t in trips) if trips else inv_date)
    subtotal, tax_amount, breakdown = _compute_tax(trips, invoice.tax_enabled, invoice.tax_mode, invoice.tax_rates)

    money_idx = [i for i, c in enumerate(cols) if c[3]]
    rows, totals = [], [Decimal(0)] * len(cols)
    for t in trips:
        row = []
        for i, (_, _, fn, money) in enumerate(cols):
            value = fn(t)
            if money:
                value = _d(value)
                totals[i] += value
            row.append(value)
        rows.append(row)

    client = invoice.client  # Bill To / Customer is always the client the trips belong to
    chosen = invoice.provider_company  # Service Provider picked on the page (a registered company)
    provider = ({"name": chosen.name, "address": chosen.address, "ntn": chosen.ntn, "strn": chosen.stn} if chosen else
                {"name": cfg.provider_name, "address": cfg.provider_address, "ntn": cfg.provider_ntn, "strn": cfg.provider_strn})
    return {
        "invoice_no": invoice.invoice_no,
        "invoice_date": inv_date,
        "due_date": inv_date + timedelta(days=invoice.payment_days),
        "payment_days": invoice.payment_days,
        "sales_tax_no": invoice.sales_tax_no,
        "period": _billing_period(start, end),
        "bill_to": {"name": client.name, "address": client.address, "ntn": client.ntn, "strn": client.stn},
        "provider": provider,
        "in_words": amount_in_words(subtotal + tax_amount),
        "notes": [re.sub(r"^(\d+[.)]|[•*-])\s*", "", line.strip())
                  for line in (invoice.notes.strip() or DEFAULT_INVOICE_NOTES).splitlines() if line.strip()],
        "subtotal": subtotal, "tax_enabled": invoice.tax_enabled, "tax_mode": invoice.tax_mode,
        "tax_amount": tax_amount, "breakdown": breakdown, "grand_total": subtotal + tax_amount,
        "headers": [c[1] for c in cols], "money_idx": money_idx, "money": [c[3] for c in cols],
        "keys": [c[0] for c in cols], "rows": rows, "totals": totals,
    }


def _safe_filename(text):
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ._()#-]", "", text)).strip(" .") or "Invoice"


def _respond(invoice, trips, cols, fmt, preview=False):
    data = _invoice_data(invoice, trips, cols)
    name = _safe_filename(f"{'Review' if preview else 'Invoice ' + invoice.invoice_no} - {invoice.client.name}")
    if fmt == "xlsx":
        response = HttpResponse(
            invoice_xlsx.build(data),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    else:
        response = HttpResponse(invoice_pdf.build(data), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
    return response


@login_required
def invoice_generate_pdf(request):
    """Two ways in from the Generate Invoice page:
      * action=generate  -> creates the invoice (gets its number, locks its trips as Invoiced)
                            and goes to Invoices Status, where it can be downloaded;
      * format=pdf|xlsx  -> a review download only: same document (numbered PREVIEW), nothing
                            is created and no trip is locked."""
    if request.method != "POST":
        return redirect("invoice_select")

    client = get_object_or_404(Client, pk=request.POST.get("client"))
    # The Service Provider dropdown lists the registered companies (Invoicing > Add Company); blank = default.
    choice = request.POST.get("provider") or ""
    provider_company = Company.objects.filter(pk=choice).first() if choice.isdigit() else None
    trip_ids = request.POST.getlist("trip_ids")
    problem = ("That Service Provider no longer exists - pick another, or leave it blank for the default."
               if choice and not provider_company else "Please tick at least one trip." if not trip_ids else "")
    if problem:
        messages.error(request, problem)
        back = {"client": client.pk, "start_date": request.POST.get("start_date") or "",
                "end_date": request.POST.get("end_date") or "",
                "sub_category": request.POST.get("sub_category") or ""}
        return redirect(f"{reverse('invoice_select')}?{urlencode(back)}")
    by_key = {c[0]: c for c in _client_columns(client)}
    # The columns arrive in the order they were dragged into on the page.
    col_keys = []
    for k in request.POST.getlist("columns"):
        if k in by_key and k not in col_keys:
            col_keys.append(k)
    if not col_keys:
        col_keys = [k for k in DEFAULT_COLUMNS if k in by_key]
    request.session["invoice_columns"] = col_keys
    posted_order = [k for k in (request.POST.get("column_order") or "").split(",") if k in by_key]
    request.session["invoice_column_order"] = posted_order or col_keys
    request.session.modified = True
    cols = [by_key[k] for k in col_keys]

    trips = list(Trip.objects.filter(pk__in=trip_ids, client=client)
                 .select_related(*TRIP_RELATED).order_by("trip_date", "id"))
    back = {"client": client.pk, "start_date": request.POST.get("start_date") or "",
            "end_date": request.POST.get("end_date") or "",
                "sub_category": request.POST.get("sub_category") or ""}
    locked = Trip.invoiced_ids().intersection(t.pk for t in trips)
    if locked:
        messages.error(request, f"{len(locked)} of the ticked trip(s) are already on an invoice - "
                                "cancel that invoice on Invoices Status to invoice them again. Nothing was created.")
        return redirect(f"{reverse('invoice_select')}?{urlencode(back)}")

    tax_enabled, tax_mode, tax_rates = _tax_inputs(request.POST)
    subtotal, tax_amount, _ = _compute_tax(trips, tax_enabled, tax_mode, tax_rates)
    try:
        payment_days = min(max(int(request.POST.get("payment_days")), 0), 365)
    except (TypeError, ValueError):
        payment_days = TaxSettings.current().payment_terms_days

    fields = dict(
        client=client, provider_company=provider_company, columns=col_keys,
        period_start=_parse_date(request.POST.get("start_date")),
        period_end=_parse_date(request.POST.get("end_date")), payment_days=payment_days,
        notes=(TaxSettings.current().invoice_notes if request.POST.get("notes_auto") == "on"
               else request.POST.get("notes") or "").strip(),
        sales_tax_no=(request.POST.get("sales_tax_no") or "").strip()[:40],
        tax_enabled=tax_enabled, tax_mode=tax_mode, tax_rates=tax_rates,
        subtotal=subtotal, tax_amount=tax_amount, grand_total=subtotal + tax_amount,
    )
    if request.POST.get("action") == "generate":
        invoice = GeneratedInvoice.objects.create(**fields, created_by=request.user if request.user.is_authenticated else None)
        invoice.trips.set(trips)
        messages.success(request, f"Invoice {invoice.invoice_no} generated for {len(trips)} trip(s). Those trips are now "
                                  "locked and read Invoiced in Operational MIS Data until this invoice is cancelled.")
        return redirect("invoice_status")
    review = GeneratedInvoice(**fields, invoice_no="PREVIEW", created_at=timezone.now())
    return _respond(review, trips, cols, request.POST.get("format"), preview=True)


@login_required
def invoice_redownload(request, invoice_id):
    invoice = get_object_or_404(GeneratedInvoice.objects.select_related("client", "provider_company"), pk=invoice_id)
    trips = list(invoice.trips.select_related(*TRIP_RELATED).order_by("trip_date", "id"))
    by_key = {c[0]: c for c in _client_columns(invoice.client)}
    cols = [by_key[k] for k in invoice.columns if k in by_key]
    return _respond(invoice, trips, cols, request.GET.get("format"))


@login_required
def invoice_status(request):
    invoices, sort_by, order, q = _invoice_list(request)
    return render(request, "operations/invoice_status.html", {
        "invoices": invoices, "q": q,
        "status_choices": GeneratedInvoice.STATUS_CHOICES,
        "status_filters": INVOICE_STATUS_FILTERS,
        "status_filter": request.GET.get("status_filter") or "",
        "sort_fields": INVOICE_SORT_FIELDS, "sort_by": sort_by, "order": order,
    })


def _invoice_list(request):
    """The Invoices Status list for the request's Sort by / Ascending-Descending / search text."""
    sort_by = request.GET.get("sort_by")
    if sort_by not in INVOICE_SORT_FIELDS:
        sort_by = "created_at"
    order = "asc" if request.GET.get("order") == "asc" else "desc"
    # "Invoice #" sorts by running number (= creation order), not alphabetically by company prefix;
    # "Service Provider" by the name shown, which for a blank provider is the Tax menu's default.
    field = {"invoice_no": "id", "provider": "provider_sort"}.get(sort_by, sort_by)
    default_provider = Value(TaxSettings.current().provider_name, output_field=CharField())
    invoices = list(
        GeneratedInvoice.objects.select_related("client", "provider_company")
        .prefetch_related(Prefetch("trips", queryset=Trip.objects.select_related("route__origin", "route__destination")))
        .annotate(provider_sort=Coalesce("provider_company__name", default_provider))
        .order_by(f"{'' if order == 'asc' else '-'}{field}", "-id"))
    q = (request.GET.get("q") or "").strip()
    if q:
        needle = q.lower()
        invoices = [
            inv for inv in invoices
            if needle in " ".join((inv.invoice_no, inv.client.name, inv.provider_name, inv.display_status,
                                   f"{inv.created_at:%d-%b-%y}", inv.cheque_no, inv.bank_name)).lower()]
    status_filter = request.GET.get("status_filter") or ""
    if status_filter in {code for code, _ in INVOICE_STATUS_FILTERS if code}:
        invoices = [
            inv for inv in invoices
            if ("OVERDUE" if inv.is_overdue else inv.status) == status_filter
        ]
    return invoices, sort_by, order, q


@login_required
def invoice_cancel(request):
    """Invoicing > Cancel Invoice: find live invoices by date / client / number, tick the ones to
    cancel and confirm once. Cancelling frees their trips so they show on Generate Invoice again."""
    src = request.POST if request.method == "POST" else request.GET
    start, end = _parse_date(src.get("start_date")), _parse_date(src.get("end_date"))
    client_id = src.get("client") if (src.get("client") or "").isdigit() else ""
    q = (src.get("q") or "").strip()

    invoices = GeneratedInvoice.objects.exclude(status="CANCELLED").select_related("client").annotate(n_trips=Count("trips"))
    if start:
        invoices = invoices.filter(created_at__date__gte=start)
    if end:
        invoices = invoices.filter(created_at__date__lte=end)
    if client_id:
        invoices = invoices.filter(client_id=client_id)
    if q:
        invoices = invoices.filter(invoice_no__icontains=q)

    keep = {k: v for k, v in (("start_date", start.isoformat() if start else ""), ("end_date", end.isoformat() if end else ""),
                              ("client", client_id), ("q", q)) if v}
    back = f"{reverse('invoice_cancel')}?{urlencode(keep)}" if keep else reverse("invoice_cancel")

    if request.method == "POST":
        ids = [i for i in request.POST.getlist("invoice") if i.isdigit()]
        if not ids:
            messages.error(request, "Tick at least one invoice to cancel.")
        elif (request.POST.get("confirm") or "").strip().upper() != "CANCEL":
            messages.error(request, "Not cancelled - type CANCEL in the box to confirm.")
        else:
            # Only invoices that are in the filtered (visible) list can be cancelled from here.
            chosen = list(invoices.filter(pk__in=ids))
            trip_count = sum(inv.n_trips for inv in chosen)
            GeneratedInvoice.objects.filter(pk__in=[inv.pk for inv in chosen]).update(status="CANCELLED")
            if chosen:
                messages.success(request, f"Cancelled {len(chosen)} invoice(s) ({', '.join(i.invoice_no for i in chosen)}). "
                                          f"Their {trip_count} trip(s) can be invoiced again.")
        return redirect(back)


@login_required
def invoice_pending(request):
    """Show a client's trips that are not on any live invoice yet."""
    client_id = (request.GET.get("client") or "").strip()
    client = Client.objects.filter(pk=client_id).first() if client_id.isdigit() else None
    live_invoiced = Trip.invoiced_ids()
    pending_counts = {
        row["client_id"]: row["count"]
        for row in Trip.objects.filter(client__isnull=False).exclude(pk__in=live_invoiced)
        .values("client_id").annotate(count=Count("id"))
    }
    pending_clients = [
        {"id": c.id, "name": c.name, "count": pending_counts[c.id]}
        for c in Client.objects.order_by("name") if c.id in pending_counts
    ]
    trips = []
    if client:
        trips_qs = Trip.objects.filter(client=client).exclude(pk__in=live_invoiced).select_related(
            "vehicle", "route__origin", "route__destination", "vehicle_type"
        ).order_by("trip_date", "id")
        trips = list(trips_qs)
    return render(request, "operations/invoice_pending.html", {
        "clients": Client.objects.order_by("name"),
        "client": client,
        "client_id": client_id,
        "trips": trips,
        "pending_clients": pending_clients,
        "pending_total": sum(item["count"] for item in pending_clients),
    })

    return render(request, "operations/invoice_cancel.html", {
        "invoices": invoices.order_by("-created_at", "-id"),
        "clients": Client.objects.order_by("name"),
        "start_date": start.isoformat() if start else "", "end_date": end.isoformat() if end else "",
        "client_id": client_id, "q": q,
    })


@login_required
def invoice_status_excel(request):
    """The Invoices Status list (same sort and search as on screen) as an Excel file."""
    invoices, _, _, _ = _invoice_list(request)
    response = HttpResponse(
        invoice_xlsx.build_status([(inv, province_taxes(inv)) for inv in invoices]),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="Invoices Status.xlsx"'
    return response


@login_required
def invoice_status_update(request, invoice_id):
    invoice = get_object_or_404(GeneratedInvoice, pk=invoice_id)
    if request.method == "POST":
        status = request.POST.get("status")
        if invoice.status == "CANCELLED":
            messages.error(request, f"{invoice.invoice_no} is cancelled - its status can't be changed. "
                                    "Generate a new invoice for those trips instead.")
        elif status == "CANCELLED":
            # Cancelling frees the trips, so a single click isn't enough: the invoice number must be typed.
            if (request.POST.get("confirm") or "").strip().upper() != invoice.invoice_no.upper():
                messages.error(request, f"Not cancelled - to cancel {invoice.invoice_no} type its invoice number to confirm.")
            else:
                invoice.status = "CANCELLED"
                invoice.save(update_fields=["status"])
                messages.success(request, f"{invoice.invoice_no} cancelled. Its {invoice.trips.count()} trip(s) can be invoiced again.")
        elif status in dict(GeneratedInvoice.STATUS_CHOICES):
            invoice.status = status
            fields = ["status"]
            if status != "DRAFT" and status != "CANCELLED" and not invoice.submission_date:
                # Submitted today unless a different date is typed in afterwards.
                invoice.submission_date = pk_today()
                fields.append("submission_date")
            invoice.save(update_fields=fields)
            if invoice.is_paid and not invoice.cheque_amount:
                messages.info(request, f"{invoice.invoice_no} marked Payment Received - "
                                       "enter its Cheque # / IBAN, Bank, Cheque Date and Amount below it and press Save.")
    return redirect(_back_to_list(request))


def _back_to_list(request):
    """Invoices Status again, keeping the Sort by / search the change was made from."""
    keep = {k: request.POST.get(k) for k in ("sort_by", "order", "q", "status_filter") if request.POST.get(k)}
    return f"{reverse('invoice_status')}?{urlencode(keep)}" if keep else reverse("invoice_status")


@login_required
def invoice_payment_update(request, invoice_id):
    """Saves an invoice's Submission Date, WHT % and - only once it is Payment Received -
    its Cheque # / IBAN, Bank Name, Cheque Date and Cheque Amount."""
    invoice = get_object_or_404(GeneratedInvoice, pk=invoice_id)
    if request.method != "POST":
        return redirect("invoice_status")
    if invoice.status == "CANCELLED":
        messages.error(request, f"{invoice.invoice_no} is cancelled - it can't be changed.")
        return redirect(_back_to_list(request))

    post, errors = request.POST, []
    try:
        wht = Decimal((post.get("wht_percent") or "").strip() or "0")
        if not Decimal(0) <= wht <= Decimal(100):
            raise InvalidOperation
        invoice.wht_percent = wht.quantize(Decimal("0.01"))
    except InvalidOperation:
        errors.append("WHT % must be a number from 0 to 100")

    if invoice.status != "DRAFT" and "submission_date" in post:
        invoice.submission_date = _parse_date(post.get("submission_date"))
    # Locked inputs are not posted, so these are only saved when the status is Payment Received
    # or the user pressed "Edit" to open them by hand.
    if invoice.is_paid or "cheque_no" in post:
        invoice.cheque_no = (post.get("cheque_no") or "").strip()[:60]
        invoice.bank_name = (post.get("bank_name") or "").strip()[:80]
        invoice.cheque_date = _parse_date(post.get("cheque_date"))
        amount = (post.get("cheque_amount") or "").replace(",", "").strip()
        try:
            invoice.cheque_amount = Decimal(amount).quantize(Decimal("0.01")) if amount else None
        except InvalidOperation:
            errors.append("Cheque Amount must be a number")

    if errors:
        messages.error(request, f"{invoice.invoice_no} not saved: {'; '.join(errors)}.")
    else:
        invoice.save(update_fields=["wht_percent", "submission_date", "cheque_no", "bank_name",
                                    "cheque_date", "cheque_amount"])
        messages.success(request, f"{invoice.invoice_no} saved.")
    return redirect(_back_to_list(request))


def province_taxes(invoice):
    """{province code: tax amount} for one saved invoice, worked out from its own trips and
    the tax settings it was generated with (the same breakdown printed on the invoice)."""
    if not invoice.tax_enabled:
        return {}
    trips = list(invoice.trips.all())
    _, _, breakdown = _compute_tax(trips, True, invoice.tax_mode, invoice.tax_rates, breakdown_by="province")
    by_label = {label: amount for label, _, _, amount in breakdown}
    return {code: by_label.get(label, Decimal(0)) for code, label in TAX_PROVINCES}


# ---------------------------------------------------------------- formatting
def _money2(value):
    return f"{value:,.2f}" if value else "-"


def _cell_text(value, money):
    if money:
        return _money2(value)
    if hasattr(value, "strftime"):
        return value.strftime("%d-%b-%y")
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    return str(value) if value not in (None, "") else ""

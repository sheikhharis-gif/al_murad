"""Client Rates > Apply Fuel Price.

Revises all of a client's rates onto a new (uploaded) fuel price in one go,
with the same formula as a hand-made entry: for every route + vehicle type +
tonnage, the latest rate becomes the base -
    Current Fuel Price = its Updated Fuel Price
    Current Rate       = its Updated Trip Cost
    Effective %        = unchanged
    Updated Fuel Price = the new fuel price, Effective Date = that price's date.
Step 1 previews every rate (old vs new trip cost); step 2 (Confirm) creates
the entries. Rates already revised on/after that date are skipped, so it can
be re-run safely.
"""
from collections import OrderedDict
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .models import Client, ClientRate, FuelProduct, FuelRateBatch, VendorFuelPrice

def _latest_rates(client, product, include_blank):
    """Latest rate per route + vehicle type + tonnage priced on `product`
    (plus, optionally, older entries saved with no fuel product)."""
    rates = ClientRate.objects.filter(client=client).select_related("route", "vehicle_type", "fuel_product", "sub_category")
    if include_blank:
        rates = rates.filter(Q(fuel_product=product) | Q(fuel_product__isnull=True))
    else:
        rates = rates.filter(fuel_product=product)
    latest = OrderedDict()
    for r in rates.order_by("-effective_date", "-id"):
        latest.setdefault((r.sub_category_id, r.route_id, r.vehicle_type_id, r.weight_tons), r)
    # Fixed rates never move with fuel - leave them out of the revision
    latest = OrderedDict((k, r) for k, r in latest.items() if r.rate_type != "FIXED")
    return sorted(latest.values(), key=lambda r: (str(r.sub_category or ""), r.route.route_code, str(r.vehicle_type or ""), r.weight_tons or 0))


def _base_fuel(base, product):
    """The fuel price `base` is on. A first entry saved with Updated Fuel Price 0
    falls back to its Current Fuel Price, then to the PSO price in force on its
    effective date (else the earliest PSO price) - a 0 base would mean no change."""
    if base.updated_fuel_price:
        return base.updated_fuel_price
    if base.current_fuel_price:
        return base.current_fuel_price
    prices = pso_fuel_prices().filter(product=product)
    on_date = prices.filter(effective_date__lte=base.effective_date).order_by("-effective_date", "-id").first()
    fallback = on_date or prices.order_by("effective_date", "id").first()
    return fallback.fuel_price if fallback else Decimal(0)


def _pct_overrides(data):
    """Effective % typed on the preview page: {rate id: Decimal} from pct_<id> fields."""
    out = {}
    for key, value in data.items():
        if key.startswith("pct_") and key[4:].isdigit() and str(value).strip() != "":
            try:
                out[int(key[4:])] = min(max(Decimal(str(value).strip()), Decimal(0)), Decimal(100))
            except Exception:
                pass
    return out


def _revise(base, new_price, pct=None, current_fuel=None):
    """New trip cost for `base` at `new_price` - same formula as ClientRate.save()."""
    current_fuel = base.updated_fuel_price if current_fuel is None else current_fuel
    current_rate = base.updated_trip_cost
    pct = base.effective_percent if pct is None else pct
    subject = current_rate * (pct / 100)
    change_pct = (new_price - current_fuel) / current_fuel * 100 if current_fuel else Decimal(0)
    adjustment = subject * (change_pct / 100)
    return {
        "current_fuel_price": current_fuel, "current_rate": current_rate, "effective_percent": pct,
        "rate_subject_to_revision": subject, "updated_fuel_price": new_price,
        "fuel_price_change_percent": change_pct, "rate_adjustment": adjustment,
        "updated_trip_cost": current_rate + adjustment,
    }


def _plan(client, price, include_blank, pcts=None):
    """pcts: Effective % typed on the preview for some rates (else each rate's own)."""
    pcts = pcts or {}
    threshold = client.fuel_revision_threshold
    rows = []
    for base in _latest_rates(client, price.product, include_blank):
        row = {"base": base, "skip": "", "base_fuel": _base_fuel(base, price.product)}
        row["pct"] = pcts.get(base.id, base.effective_percent)
        # Fuel move since the price this rate was LAST REVISED on. A move below the client's
        # threshold creates no entry, so the base stays put and small moves add up until
        # together they cross it - then the full change is applied.
        move = ((price.fuel_price - row["base_fuel"]) / row["base_fuel"] * 100) if row["base_fuel"] else Decimal(0)
        if base.effective_date >= price.effective_date:
            row["skip"] = f"Already revised on {base.effective_date:%d-%b-%y}"
        elif threshold and abs(move) < threshold:
            row["skip"] = (f"Fuel moved {move:+.2f}% since {row['base_fuel']} - "
                           f"below this client's {threshold.normalize():f}% threshold")
            row["below_threshold"] = True
        else:
            row["new"] = _revise(base, price.fuel_price, row["pct"], row["base_fuel"])
            row["diff"] = row["new"]["updated_trip_cost"] - base.updated_trip_cost
        rows.append(row)
    return rows


def _preview_excel(client, price, rows):
    """The preview table (with any Effective % typed on the page) as an Excel file."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Fuel price preview"
    ws["A1"] = f"{client.name} - Apply Fuel Price preview"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = (f"New fuel price: {price.product.name} {price.fuel_price} effective {price.effective_date:%d-%b-%y}"
                " (preview only - nothing has been changed)")
    heads = ["Sub-Category", "Route", "Vehicle Type", "Tons", "Current Fuel", "Current Fuel Date", "New Fuel",
             "Change %", "Effective %", "Current Trip Cost", "New Trip Cost", "Difference", "Status"]
    ws.append([])
    ws.append(heads)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="ED7D31")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    num = lambda v: float(v) if v is not None else None
    for row in rows:
        b = row["base"]
        head = [str(b.sub_category or ""), b.route.route_code.upper(), str(b.vehicle_type or ""),
                num(b.weight_tons), num(row["base_fuel"]), b.effective_date.strftime("%d-%b-%y")]
        if row["skip"]:
            ws.append(head + [None, None, None, num(b.updated_trip_cost), None, None, row["skip"] + " - left as is"])
        else:
            n = row["new"]
            ws.append(head + [num(n["updated_fuel_price"]), round(num(n["fuel_price_change_percent"]), 2),
                              num(row["pct"]), num(b.updated_trip_cost), round(num(n["updated_trip_cost"]), 2),
                              round(num(row["diff"]), 2), "Will be updated"])
    for col in (5, 7, 10, 11, 12):
        for cell in ws[get_column_letter(col)][4:]:
            cell.number_format = "#,##0.00"
    for i, w in enumerate([16, 12, 16, 8, 13, 15, 11, 10, 11, 17, 15, 13, 44], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A5"
    resp = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    safe = "".join(ch if ch.isalnum() else "_" for ch in client.name)[:40]
    resp["Content-Disposition"] = f'attachment; filename="fuel_preview_{safe}_{price.effective_date:%Y%m%d}.xlsx"'
    wb.save(resp)
    return resp


def client_rate_apply_fuel(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    price = pso_fuel_prices().select_related("product").filter(pk=request.POST.get("price") or request.GET.get("price") or None).first()
    include_blank = (request.POST.get("include_blank") or request.GET.get("include_blank")) == "1"
    back = redirect("client_rates", client_id=client.id)
    if not price:
        messages.error(request, "Apply Fuel Price: choose the new fuel price first.")
        return back

    rows = _plan(client, price, include_blank, _pct_overrides(request.POST if request.method == "POST" else request.GET))

    if request.method == "POST" and request.POST.get("excel"):
        return _preview_excel(client, price, rows)

    if request.method == "POST":
        to_create = []
        for row in rows:
            if row["skip"]:
                continue
            base = row["base"]
            to_create.append(ClientRate(
                client=client, sub_category_id=base.sub_category_id, route_id=base.route_id,
                vehicle_type_id=base.vehicle_type_id,
                weight_tons=base.weight_tons, fuel_product=price.product,
                effective_date=price.effective_date, **row["new"],
            ))
        with transaction.atomic():
            if to_create:
                batch = FuelRateBatch.objects.create(
                    client=client, product=price.product, fuel_price=price.fuel_price,
                    effective_date=price.effective_date, rate_count=len(to_create),
                    created_by=request.user if request.user.is_authenticated else None)
                for rate in to_create:
                    rate.fuel_batch = batch
            # Values are worked out above from each rate's own latest entry;
            # bulk_create keeps ClientRate.save() from re-picking the base.
            ClientRate.objects.bulk_create(to_create)
        from operations.models import refresh_trip_freight
        for c in to_create:
            refresh_trip_freight(c.client_id, c.route_id, c.vehicle_type_id, c.weight_tons, c.sub_category_id)
        skipped = len(rows) - len(to_create)
        if to_create:
            messages.success(request, f"Updated {len(to_create)} rate(s) to {price.product.name} "
                             f"{price.fuel_price} effective {price.effective_date:%d-%b-%y}."
                             + (f" {skipped} already up to date, left as is." if skipped else ""))
        else:
            messages.info(request, "Nothing to update - all rates are already on this or a newer fuel price.")
        return back

    # Which fuel prices the rates are on today (usually one group)
    basis = OrderedDict()
    for row in rows:
        b = row["base"]
        key = (row["base_fuel"], b.effective_date)
        basis[key] = basis.get(key, 0) + 1
    return render(request, "clients/client_rates_apply_fuel.html", {
        "client": client, "price": price, "rows": rows, "include_blank": include_blank,
        "basis": [(p, d, n) for (p, d), n in sorted(basis.items(), key=lambda kv: kv[0][1], reverse=True)],
        "to_update": sum(1 for r in rows if not r["skip"]),
        "back_url": reverse("client_rates", args=[client.id]),
    })


def _blocking(rate):
    """True if a newer entry has been made on top of this one (same route /
    type / tonnage) - undoing it would pull the ground out from under that."""
    return ClientRate.objects.filter(
        client_id=rate.client_id, route_id=rate.route_id, vehicle_type_id=rate.vehicle_type_id,
        weight_tons=rate.weight_tons, sub_category_id=rate.sub_category_id,
    ).filter(Q(effective_date__gt=rate.effective_date) | Q(effective_date=rate.effective_date, id__gt=rate.id)).exists()


def client_rate_fuel_undo(request, client_id, batch_id):
    """Undo one Apply Fuel Price run: delete the entries it created, which
    puts every rate (and the trips priced off them) back where it was."""
    client = get_object_or_404(Client, id=client_id)
    batch = get_object_or_404(FuelRateBatch, id=batch_id, client=client)
    back = redirect("client_rates", client_id=client.id)
    if request.method != "POST":
        return back
    rates = list(batch.rates.all())
    blocked = [r for r in rates if _blocking(r)]
    if blocked:
        messages.error(request, f"Can't undo the {batch.fuel_price} ({batch.effective_date:%d-%b-%y}) update: "
                       f"{len(blocked)} of its rate(s) already have newer entries on top. Undo the newer update first.")
        return back
    with transaction.atomic():
        # Deleting each rate re-prices its trips (ClientRate post_delete signal)
        for rate in rates:
            rate.delete()
        batch.delete()
    messages.success(request, f"Undone: fuel price {batch.fuel_price} effective {batch.effective_date:%d-%b-%y} - "
                     f"{len(rates)} rate entr{'y' if len(rates) == 1 else 'ies'} removed, rates and trip charges are back to before.")
    return back


def pso_fuel_prices():
    """The official PSO prices entered on Suppliers > Fuel Rates - the index
    client rates are revised on. Prices a supplier/pump has on its own vendor
    form are purchase prices, not the index, and are left out."""
    return VendorFuelPrice.objects.filter(vendor__name__iexact="PSO")


def _annotate_moves(client, prices, products):
    """So nobody has to preview date by date: for each product, the fuel price the
    client's rates are on now (the most common base), and on every newer PSO price
    its move % from that base. With a threshold, `crosses` marks prices at/over it
    and the EARLIEST such date is returned per product as the one to apply next.
    Returns [{"product_id", "base", "base_date", "due" (price obj or None)}]."""
    threshold = client.fuel_revision_threshold
    out = []
    for product in products:
        rates = _latest_rates(client, product, include_blank=True)
        if not rates:
            continue
        counts = {}
        for r in rates:
            b = _base_fuel(r, product)
            counts[b] = counts.get(b, 0) + 1
        base = max(counts.items(), key=lambda kv: kv[1])[0]
        base_date = max(r.effective_date for r in rates)
        due = None
        for p in sorted((p for p in prices if p.product_id == product.id), key=lambda p: (p.effective_date, p.id)):
            eligible = [r for r in rates if r.effective_date < p.effective_date]
            p.already_applied = not eligible
            if not eligible or not base:
                continue
            p.move = (p.fuel_price - base) / base * 100
            p.crosses = bool(threshold) and abs(p.move) >= threshold
            # A fuel date can already exist for some route/type combinations
            # while others still need it. Keep the date selectable until every
            # eligible latest rate is already on or after it; _plan skips only
            # those individual combinations that were previously revised.
            if p.crosses and due is None:
                due = p
                p.is_due = True
        out.append({"product_id": product.id, "base": base, "base_date": base_date, "due": due})
    return out


def fuel_price_choices(client):
    """For the Apply Fuel Price window: every PSO fuel price (newest first) by
    product, plus how many of the client's rates have no fuel product set."""
    # a 0 price is a deleted/blank entry, never a real price to apply - keep it out of the list
    prices = list(pso_fuel_prices().filter(fuel_price__gt=0).select_related("product")
                  .order_by("-effective_date", "-id"))
    products = FuelProduct.objects.filter(pk__in={p.product_id for p in prices}).order_by("name")
    for p in prices:
        p.already_applied = False
        p.move, p.crosses, p.is_due = None, False, False
    fuel_due = _annotate_moves(client, prices, products)
    return {
        "fuel_due": fuel_due,
        "fuel_products": products,
        "fuel_prices": prices,
        "fuel_batches": FuelRateBatch.objects.filter(client=client).select_related("product", "created_by")[:5],
        "blank_product_rates": ClientRate.objects.filter(client=client, fuel_product__isnull=True).count(),
    }

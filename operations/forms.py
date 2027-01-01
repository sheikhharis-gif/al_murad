import datetime as dt
import json
from decimal import Decimal
from zoneinfo import ZoneInfo

from django import forms
from django.db.models import Q
from django.forms import inlineformset_factory
from django.utils import timezone
from .models import Job, Trip, JobExpense, JobFuelEntry
from masters.models import (
    Vehicle, VehicleType, Client, ClientRate, ClientSubCategory, Route, Vendor, FuelProduct, City, StopoverRate, stopover_amount,
)


def defined_route_label(route):
    """Show readable city endpoints while keeping route codes internal."""
    return f"{route.origin.name.upper()}-{route.destination.name.upper()}"


class ClientSelect(forms.Select):
    """Client dropdown whose options say whether the client has stopover
    charges (data-stopover), so the trip row can show/hide those fields."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None and instance.has_stopover:
            option["attrs"]["data-stopover"] = "1"
        if instance is not None and instance.manual_tonnage:
            option["attrs"]["data-manual-tonnage"] = "1"
        return option

# -----------------------
# JOB FORM (header only - date, vehicle, trip advance, remarks)
# -----------------------
class VehicleJobChoiceField(forms.ModelChoiceField):
    """Shows each vehicle next to its current Job # if it already has a
    still-open one. The real number for a brand-new Job is only decided by
    the database at the moment it's actually created (AutoField), so it
    can't be previewed here - showing a guessed "next serial" made every
    vehicle without an open Job display the same fake number."""

    def label_from_instance(self, vehicle):
        open_job = (
            Job.objects.filter(vehicle=vehicle)
            .exclude(status__in=["completed", "cancelled"])
            .order_by("-job_number")
            .first()
        )
        if open_job:
            return f"JOB #{open_job.job_number:05d} | {vehicle.vehicle_number}"
        return f"NEW JOB | {vehicle.vehicle_number}"


class JobForm(forms.ModelForm):
    vehicle = VehicleJobChoiceField(
        queryset=Vehicle.objects.none(), required=False,
        widget=forms.Select(attrs={
            "class": "form-select dropdown-search-select",
            "data-match": "contains", "data-theme": "light",
            "data-placeholder": "Type vehicle number or job # ...",
            "data-empty-text": "No matching vehicle",
        }),
    )

    # Not Job model fields - "Rental" just picks/creates a Vehicle record
    # (vehicle_mode="RENTAL") on the fly from a typed-in number instead of
    # requiring the vehicle be pre-registered in Vehicles master data first.
    # Everything downstream (Job.vehicle, Trip meter chaining, freight
    # matching, the invoice PDF's existing Own/Rental branch) then works
    # exactly as it already does for fleet vehicles - no schema change needed.
    is_rental = forms.BooleanField(
        required=False, label="Rental Vehicle",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input", "role": "switch", "id": "id_is_rental"}),
    )
    rental_vehicle_number = forms.CharField(
        required=False, label="Rental Vehicle Number",
        widget=forms.TextInput(attrs={
            "class": "form-control", "placeholder": "e.g. ABC-123", "data-uppercase": "1",
            "id": "id_rental_vehicle_number",
        }),
    )

    class Meta:
        model = Job
        fields = ["vehicle", "rental_supplier", "rental_month", "job_date", "trip_advance", "remarks"]
        widgets = {
            "rental_month": forms.DateInput(attrs={"class": "form-control", "type": "month"}, format="%Y-%m"),
            "rental_supplier": forms.Select(attrs={
                "class": "form-select dropdown-search-select", "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Type supplier name to search...", "data-empty-text": "No matching supplier"}),
            "job_date": forms.DateInput(attrs={"class": "form-control datepicker"}),
            "trip_advance": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "remarks": forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "Voyage details...", "data-uppercase": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle"].queryset = Vehicle.objects.filter(is_active=True).order_by("vehicle_number")
        self.fields["vehicle"].empty_label = "--- Select Vehicle ---"
        # Suppliers whose Supplier Type is a vehicle provider (e.g. "VEHICLE PROVIDER"),
        # plus this job's own supplier even if since changed / deactivated.
        from masters.models import Vendor
        providers = Q(is_active=True) & (Q(supplier_type__name__icontains="VEHICLE") | Q(supplier_type__name__icontains="RENTAL"))
        self.fields["rental_supplier"].queryset = Vendor.objects.filter(
            providers | Q(pk=self.instance.rental_supplier_id)).order_by("name")
        self.fields["rental_supplier"].empty_label = "--- Select Supplier ---"
        self.fields["rental_month"].input_formats = ["%Y-%m", "%Y-%m-%d"]
        # A monthly rental job is just supplier + month: it has no job Date / Trip Advance
        # boxes (the date is taken as the 1st of its month). Own-vehicle jobs still need a Date.
        self.fields["job_date"].required = False
        self.fields["trip_advance"].required = False
        if not self.instance.pk and not self.initial.get("rental_month"):
            self.initial["rental_month"] = timezone.localdate(timezone=ZoneInfo("Asia/Karachi")).replace(day=1)
        if self.instance.pk and self.instance.rental_pool:
            self.fields["is_rental"].initial = True
        if self.instance.pk and self.instance.vehicle_id and self.instance.vehicle.vehicle_mode == "RENTAL":
            self.fields["is_rental"].initial = True
            self.fields["rental_vehicle_number"].initial = self.instance.vehicle.vehicle_number

    @property
    def single_rental(self):
        """An older rental job tied to one vehicle (made before monthly rental jobs)."""
        return bool(self.instance.pk and not self.instance.rental_pool and self.instance.vehicle_id
                    and self.instance.vehicle.vehicle_mode == "RENTAL")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_rental") and not self.single_rental:
            # Monthly rental job: supplier + month, no single vehicle.
            if not cleaned.get("rental_supplier"):
                self.add_error("rental_supplier", "Choose the rental supplier.")
            if not cleaned.get("rental_month"):
                self.add_error("rental_month", "Choose the month.")
            else:
                cleaned["rental_month"] = cleaned["rental_month"].replace(day=1)
                cleaned["job_date"] = cleaned["rental_month"]
            if cleaned.get("trip_advance") is None:
                cleaned["trip_advance"] = self.instance.trip_advance or Decimal(0)
            cleaned["vehicle"] = None
            self.instance.rental_pool = True
            return cleaned
        if not cleaned.get("job_date") and "job_date" not in self.errors:
            self.add_error("job_date", "Date is required.")
        if cleaned.get("trip_advance") is None and "trip_advance" not in self.errors:
            cleaned["trip_advance"] = Decimal(0)
        if cleaned.get("is_rental"):
            number = (cleaned.get("rental_vehicle_number") or "").strip().upper()
            if not number:
                self.add_error("rental_vehicle_number", "Rental vehicle number is required.")
            else:
                vehicle, _ = Vehicle.objects.get_or_create(
                    vehicle_number=number, defaults={"vehicle_mode": "RENTAL"}
                )
                cleaned["vehicle"] = vehicle
        # else: a vehicle here is now optional - left blank, each trip picks its own
        # (Vehicle # dropdown on the trip row) instead of one fixed for the whole Job.
        if not cleaned.get("is_rental"):
            cleaned["rental_supplier"] = None  # only rental jobs have a supplier
        cleaned["rental_month"] = None
        return cleaned

    def clean_remarks(self):
        return (self.cleaned_data.get("remarks") or "").upper()


# -----------------------
# TRIP FORM (one leg of a Job)
# -----------------------
class SubCategorySelect(forms.Select):
    """Sub-Category dropdown whose options remember which client they belong
    to (data-client), so the page can show only the chosen client's."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-client"] = instance.client_id
        return option


class DefinedRouteSelect(forms.Select):
    """Route options expose exact endpoint IDs for the stopover rate comparison."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-origin"] = instance.origin_id
            option["attrs"]["data-destination"] = instance.destination_id
        return option


class StopoverCitySelect(forms.Select):
    """City dropdown whose options carry their stopover band (data-zone:
    KHI = within Karachi, OTHER), so the page can look up the charge."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-zone"] = instance.stopover_zone
        return option


class VehicleSelect(forms.Select):
    """Vehicle dropdown whose options carry the vehicle's type (data-vehicle-type),
    so JS can auto-fill Vehicle Type when a vehicle is selected on a trip."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None and instance.vehicle_type_id:
            option["attrs"]["data-vehicle-type"] = instance.vehicle_type_id
        return option


class OptionalStopoverCitiesField(forms.ModelMultipleChoiceField):
    """Ignore unfilled additional-stop rows without accepting invalid city IDs."""

    def clean(self, value):
        if isinstance(value, (list, tuple)):
            value = [city for city in value if city not in ("", None)]
        return super().clean(value)


class TripForm(forms.ModelForm):
    extra_stopover_cities = OptionalStopoverCitiesField(queryset=City.objects.order_by("name"), required=False)

    class Meta:
        model = Trip
        labels = {"route": "Defined Route"}
        fields = [
            "trip_date", "auto_times", "client", "empty_trip", "sub_category", "bilty_number", "weight", "route", "vehicle_type", "rate_vehicle_type", "rate_weight",
            "reached_at", "departed_at", "arrived_at", "delivered_at",
            "stopover_city", "extra_stopover_cities", "stopover_bilty_numbers", "stopover_charges", "additional_charges", "remarks",
            "trip_fare", "trip_fuel", "trip_weighbridge", "trip_loading", "trip_offloading",
        ]
        widgets = {
            **{f: forms.NumberInput(attrs={"class": "form-control form-control-sm trip-exp", "step": "0.01", "placeholder": "0"})
               for f in ("trip_fare", "trip_fuel", "trip_weighbridge", "trip_loading", "trip_offloading")},
            "trip_date": forms.DateInput(attrs={"class": "form-control form-control-sm trip-date", "type": "date"}),
            "auto_times": forms.CheckboxInput(attrs={"class": "form-check-input trip-auto-times"}),
            "client": ClientSelect(attrs={
                "class": "form-select form-select-sm trip-client dropdown-search-select",
                "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Type client...", "data-empty-text": "No matching client",
            }),
            "empty_trip": forms.CheckboxInput(attrs={"class": "form-check-input trip-empty"}),
            "sub_category": SubCategorySelect(attrs={"class": "form-select form-select-sm trip-subcategory"}),
            "bilty_number": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Bilty #"}),
            "weight": forms.NumberInput(attrs={"class": "form-control form-control-sm trip-weight", "step": "0.01", "placeholder": "Weight (Tons)"}),
            "rate_vehicle_type": forms.HiddenInput(),
            "rate_weight": forms.HiddenInput(),
            "route": DefinedRouteSelect(attrs={
                "class": "form-select form-select-sm dropdown-search-select",
                "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Search origin or destination city...", "data-empty-text": "No matching defined route",
            }),
            "vehicle_type": forms.Select(attrs={
                "class": "form-select form-select-sm dropdown-search-select",
                "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Type vehicle type...", "data-empty-text": "No matching vehicle type",
            }),
            # type="datetime-local"'s displayed AM/PM-vs-24hr format is fixed
            # by the browser's own UI language and can't be overridden from
            # the page at all (confirmed - lang="en-GB" on the element does
            # nothing in Chromium). Forcing 24-hour therefore needs flatpickr
            # (enhanceDatetimepickers in app.js, time_24hr:true) same as
            # before, but this time with clickOpens:false so focusing/typing
            # into the field no longer pops the calendar open over it -
            # typing straight into the box now works exactly like the native
            # widget did, it just displays/parses 24-hour text.
            "reached_at": forms.DateTimeInput(attrs={"class": "form-control form-control-sm datetimepicker"}, format="%Y-%m-%d %H:%M"),
            "departed_at": forms.DateTimeInput(attrs={"class": "form-control form-control-sm datetimepicker"}, format="%Y-%m-%d %H:%M"),
            "arrived_at": forms.DateTimeInput(attrs={"class": "form-control form-control-sm datetimepicker"}, format="%Y-%m-%d %H:%M"),
            "delivered_at": forms.DateTimeInput(attrs={"class": "form-control form-control-sm datetimepicker"}, format="%Y-%m-%d %H:%M"),
            "stopover_city": StopoverCitySelect(attrs={"class": "form-select form-select-sm trip-stopover-city"}),
            "stopover_bilty_numbers": forms.HiddenInput(attrs={"class": "trip-stopover-bilties"}),
            "stopover_charges": forms.NumberInput(attrs={
                "class": "form-control form-control-sm trip-stopover-charges", "step": "0.01", "placeholder": "Auto",
            }),
            "additional_charges": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01", "placeholder": "0.00"}),
            "remarks": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Remarks", "data-uppercase": "1"}),
        }

    # Monthly rental job only: the hired vehicle's number, typed per trip
    rental_vehicle_number = forms.CharField(
        required=False, label="Vehicle #",
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "e.g. TLH-985", "data-uppercase": "1"}))

    # A Job started without its own fixed vehicle: each trip picks one here instead
    # (BaseTripFormSet drops this field again on a Job that already has one).
    vehicle = forms.ModelChoiceField(
        queryset=Vehicle.objects.none(), required=False, label="Vehicle #",
        widget=VehicleSelect(attrs={
            "class": "form-select form-select-sm dropdown-search-select",
            "data-match": "contains", "data-theme": "light",
            "data-placeholder": "Type vehicle number...", "data-empty-text": "No matching vehicle",
        }))

    rental_pool = False  # set by the formset for a monthly rental job
    allow_incomplete_draft = False  # set only on new rows in the job-sheet formset

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in Trip.TRIP_EXPENSE_FIELDS:
            self.fields[f].required = False
        # Additional charges are optional; an explicit blank means zero.
        self.fields["additional_charges"].required = False
        if self.instance.pk and self.instance.vehicle_id:
            self.initial.setdefault("rental_vehicle_number", self.instance.vehicle.vehicle_number)
            self.initial.setdefault("vehicle", self.instance.vehicle_id)
        self.fields["vehicle"].queryset = Vehicle.objects.filter(is_active=True).order_by("vehicle_number")
        self.fields["vehicle"].empty_label = "--- Select Vehicle ---"
        # Active clients, plus this trip's own client even if it's since been
        # deactivated - otherwise the trip could never be saved again.
        self.fields["client"].queryset = Client.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.client_id)).order_by("name")
        self.fields["client"].empty_label = "--- Select Client ---"
        self.fields["sub_category"].queryset = ClientSubCategory.objects.filter(
            client__has_sub_categories=True).select_related("client").order_by("name")
        self.fields["sub_category"].empty_label = "--- Sub-Category ---"
        self.fields["stopover_city"].queryset = City.objects.order_by("name")
        self.fields["stopover_city"].empty_label = "--- No Stopover ---"
        # Left blank, the charge is filled in from the Stopover Rates table
        # (vehicle type x city band); typing a value overrides it.
        self.fields["stopover_charges"].required = False
        rates = {}  # client -> vehicle type -> stop location -> charges
        for r in StopoverRate.objects.all():
            rates.setdefault(str(r.client_id), {}).setdefault(str(r.vehicle_type_id), {})[r.zone] = str(r.amount)
        self.fields["stopover_charges"].widget.attrs["data-rates"] = json.dumps(rates)
        self.fields["route"].queryset = Route.objects.select_related("origin", "destination").order_by("route_code")
        self.fields["route"].label = "Defined Route"
        self.fields["route"].empty_label = "--- Select Defined Route ---"
        self.fields["route"].label_from_instance = defined_route_label
        self.fields["vehicle_type"].queryset = VehicleType.objects.order_by("name")
        self.fields["vehicle_type"].empty_label = "--- Vehicle Type ---"
        # New trips open with today's date pre-filled (it's still only saved
        # if the rest of the row is filled in - an untouched extra row stays
        # "unchanged" since the date matches its initial value).
        if not self.instance.pk and not self.initial.get("trip_date"):
            # Server TIME_ZONE is UTC, so use Pakistan time for "today" -
            # otherwise trips added between 12am and 5am PKT default to yesterday.
            self.initial["trip_date"] = timezone.localdate(timezone=ZoneInfo("Asia/Karachi"))
        # ...and Reached Date & Time with the current Pakistan time. Saved
        # times are stored/shown as-is under the UTC setting (that's how
        # everyone already types them), so the Karachi wall-clock time is
        # labelled UTC rather than converted.
        if not self.instance.pk:
            now = timezone.localtime(timezone.now(), ZoneInfo("Asia/Karachi")).replace(
                tzinfo=dt.timezone.utc, second=0, microsecond=0)
            # Only Reached - the other three are filled in as the trip moves
            # on, and together they drive the trip's Status (At Loading ->
            # Departured -> Arrived -> Delivered).
            self.initial.setdefault("reached_at", now)

    def clean(self):
        cleaned = super().clean()
        for f in Trip.TRIP_EXPENSE_FIELDS:
            if f in self.fields and cleaned.get(f) is None:
                cleaned[f] = Decimal(0)
        # Auto: all four times = the trip date at 00:00 (stored as typed, like
        # every other trip time under the UTC setting)
        if cleaned.get("auto_times") and cleaned.get("trip_date"):
            midnight = dt.datetime.combine(cleaned["trip_date"], dt.time(0, 0), tzinfo=dt.timezone.utc)
            for f in ("reached_at", "departed_at", "arrived_at", "delivered_at"):
                cleaned[f] = midnight
                self.errors.pop(f, None)
        if self.rental_pool:
            number = (cleaned.get("rental_vehicle_number") or "").strip().upper()
            if not number:
                self.add_error("rental_vehicle_number", "Enter the hired vehicle's number.")
            else:
                vehicle, _ = Vehicle.objects.get_or_create(vehicle_number=number, defaults={"vehicle_mode": "RENTAL"})
                self.instance.vehicle = vehicle
                if not cleaned.get("vehicle_type") and not vehicle.vehicle_type_id:
                    self.add_error("vehicle_type", "Choose the vehicle type (it sets the rate).")
        elif "vehicle" in self.fields:
            # This Job has no fixed vehicle - this trip must choose its own.
            vehicle = cleaned.get("vehicle")
            if not vehicle:
                self.add_error("vehicle", "Choose this trip's vehicle.")
            else:
                self.instance.vehicle = vehicle
                if not cleaned.get("vehicle_type") and not vehicle.vehicle_type_id:
                    self.add_error("vehicle_type", "Choose the vehicle type (it sets the rate).")

        client = sub = None
        if cleaned.get("empty_trip"):
            # No cargo, no customer - Client / Sub-Category / Weight don't apply.
            cleaned["client"] = cleaned["sub_category"] = cleaned["weight"] = None
            for f in ("client", "sub_category", "weight"):
                self.errors.pop(f, None)
        else:
            client, sub = cleaned.get("client"), cleaned.get("sub_category")
            if not client and "client" not in self.errors:
                self.add_error("client", "Please select a client.")
            elif sub and client and sub.client_id != client.pk:
                self.add_error("sub_category", f"{sub.name} doesn't belong to {client.name}.")
            elif client and not sub and client.has_sub_categories and client.sub_categories.exists():
                self.add_error("sub_category", f"{client.name} has sub-categories ({', '.join(s.name for s in client.sub_categories.all())}) - please choose one.")

        # A newly selected loaded-trip route must have a rate for that client.
        # Preserve existing historical routes even if their rate was removed.
        route = cleaned.get("route")
        if client and route and not cleaned.get("empty_trip"):
            unchanged = self.instance.pk and self.instance.client_id == client.pk and self.instance.route_id == route.pk
            if not unchanged and not ClientRate.objects.filter(client=client, route=route).exists():
                self.add_error("route", "Choose a defined route with a rate for this client.")

        # Rate category is a pair: both or neither (and none on an Empty Trip)
        if cleaned.get("empty_trip") or not (cleaned.get("rate_vehicle_type") and cleaned.get("rate_weight") is not None):
            cleaned["rate_vehicle_type"] = cleaned["rate_weight"] = None

        city, charges = cleaned.get("stopover_city"), cleaned.get("stopover_charges")
        raw = cleaned.get("stopover_bilty_numbers")
        if self.instance.pk and self.add_prefix("stopover_bilty_numbers") not in self.data:
            raw = self.instance.stopover_bilty_numbers
        raw = raw if raw is not None else {}
        # The related City set is unique by design. Recover the ordered posted
        # occurrences only after the ModelMultipleChoiceField validates every ID.
        available = {str(c.pk): c for c in (cleaned.get("extra_stopover_cities") or [])}
        posted = self.posted_value("extra_stopover_cities") or []
        extras = [available[str(v)] for v in posted if str(v) in available]
        if isinstance(raw, list):
            actual = [str(c.pk) for c in ([city] + extras if city else extras)]
            valid = all(isinstance(item, dict) and isinstance(item.get("bilty"), str)
                        and len(item["bilty"].strip()) <= 50 for item in raw)
            if not valid or [str(item.get("city_id")) for item in raw] != actual:
                self.add_error("stopover_bilty_numbers", "Invalid stopover rows or Bilty numbers. Please reload and try again.")
            else:
                cleaned["stopover_bilty_numbers"] = [
                    {"city_id": str(item["city_id"]), "bilty": item["bilty"].strip()} for item in raw]
        elif isinstance(raw, dict):
            # Legacy browser submissions use one number per city; keep their
            # original behavior. Do not let an old page erase repeated stops.
            if self.instance.pk and isinstance(self.instance.stopover_bilty_numbers, list):
                self.add_error("stopover_bilty_numbers", "Reload the job sheet before editing stopovers.")
            extras = list({c.pk: c for c in extras if not city or c.pk != city.pk}.values())
            allowed = {str(c.pk) for c in ([city] + extras if city else [])}
            bilties = {}
            for key, value in raw.items():
                if key not in allowed:
                    continue
                if not isinstance(value, str) or len(value.strip()) > 50:
                    self.add_error("stopover_bilty_numbers", "Each stopover Bilty # must be at most 50 characters.")
                    break
                if value.strip():
                    bilties[key] = value.strip()
            cleaned["stopover_bilty_numbers"] = bilties
        else:
            self.add_error("stopover_bilty_numbers", "Invalid stopover Bilty numbers.")
        if "stopover_charges" not in self.errors:
            if not city:
                if charges or extras:
                    self.add_error("stopover_city", "Choose the first stopover city before adding more stops.")
                cleaned["stopover_charges"] = Decimal(0)
                extras = []
            elif charges is None:
                vt = cleaned.get("vehicle_type")
                amounts = [stopover_amount(client.pk if client else None, vt.pk if vt else None, c)
                           for c in [city] + extras]
                if any(a is None for a in amounts):
                    self.add_error("stopover_charges", "A stopover has no configured rate. Enter the confirmed total.")
                else:
                    cleaned["stopover_charges"] = sum(amounts, Decimal(0))
        # Keep the unique relation for existing queries; the ordered JSON list
        # is authoritative for each stop occurrence and its own Bilty.
        cleaned["extra_stopover_cities"] = City.objects.filter(pk__in=[c.pk for c in extras])
        return cleaned

    def clean_additional_charges(self):
        # Older forms missing this field must not erase a saved amount.
        if self.instance.pk and self.add_prefix("additional_charges") not in self.data:
            return self.instance.additional_charges
        value = self.cleaned_data.get("additional_charges")
        return value if value is not None else Decimal(0)

    def clean_remarks(self):
        return (self.cleaned_data.get("remarks") or "").upper()

    # Pre-filled on new rows, so on their own they don't count as "the user
    # filled this row in" - otherwise an untouched blank row would fail
    # validation (its time default moves on by the time the page is saved).
    AUTO_FILLED = {"trip_date", "reached_at", "departed_at", "arrived_at", "delivered_at", "vehicle_type", "stopover_bilty_numbers"}

    def posted_value(self, name):
        if name not in self.fields:
            return None
        return self.fields[name].widget.value_from_datadict(self.data, self.files, self.add_prefix(name))

    def incomplete_draft(self):
        """Only defer NEW rows with missing essentials; invalid nonblank values still validate."""
        if not self.allow_incomplete_draft or self.instance.pk or not self.is_bound:
            return False
        def missing(name):
            value = self.posted_value(name)
            return value is None or (isinstance(value, str) and not value.strip())
        if missing("trip_date") or missing("route"):
            return True
        if not self.posted_value("empty_trip"):
            if missing("client"):
                return True
            raw_client = self.posted_value("client")
            # A client requiring a sub-category is incomplete until selected.
            if missing("sub_category") and str(raw_client).isdigit():
                if ClientSubCategory.objects.filter(client_id=raw_client, client__has_sub_categories=True).exists():
                    return True
        if self.rental_pool:
            if missing("rental_vehicle_number"):
                return True
            if missing("vehicle_type"):
                number = str(self.posted_value("rental_vehicle_number")).strip().upper()
                if not Vehicle.objects.filter(vehicle_number=number, vehicle_type__isnull=False).exists():
                    return True
        elif "vehicle" in self.fields:
            if missing("vehicle"):
                return True
            raw_vehicle = self.posted_value("vehicle")
            if missing("vehicle_type") and str(raw_vehicle).isdigit():
                if Vehicle.objects.filter(pk=raw_vehicle, vehicle_type__isnull=True).exists():
                    return True
        return False

    def draft_initial(self):
        """Restore the submitted unsaved row after the redirect, never write it as a Trip."""
        result = {}
        for name in self.fields:
            if name in {"id", "job", "DELETE", "ORDER"}:
                continue
            value = self.posted_value(name)
            if name == "stopover_bilty_numbers":
                try:
                    value = json.loads(value) if value else {}
                except (ValueError, TypeError):
                    value = {}
            if value is not None:
                result[name] = value
        return result

    def has_changed(self):
        if self.instance.pk:
            return super().has_changed()
        if self.incomplete_draft():
            return False
        auto = set(self.AUTO_FILLED)
        # An untouched cloned row may carry a blank in place of the default 0.
        if self.data.get(self.add_prefix("additional_charges"), "") in ("", None):
            auto.add("additional_charges")
        return any(name not in auto for name in self.changed_data)


class BaseTripFormSet(forms.BaseInlineFormSet):
    def __init__(self, *args, lock_existing=False, allow_incomplete_drafts=False, **kwargs):
        self.lock_existing = lock_existing
        self.allow_incomplete_drafts = allow_incomplete_drafts
        super().__init__(*args, **kwargs)

    def pending_draft_initials(self):
        # Do not keep deliberately deleted rows or rows that were actually saved.
        return [form.draft_initial() for form in self.extra_forms
                if form.incomplete_draft() and not form.posted_value("DELETE")]

    def _construct_form(self, i, **kwargs):
        form = super()._construct_form(i, **kwargs)
        form.allow_incomplete_draft = self.allow_incomplete_drafts and i >= self.initial_form_count()
        form.rental_pool = bool(getattr(self.instance, "rental_pool", False))
        if not form.rental_pool:
            # only a monthly rental job's trips carry their own vehicle # and expenses
            del form.fields["rental_vehicle_number"]
            for f in Trip.TRIP_EXPENSE_FIELDS:
                del form.fields[f]
        # A per-trip Vehicle # dropdown only shows up when this Job has no fixed vehicle
        # of its own (rental_pool already has rental_vehicle_number for that instead).
        if form.rental_pool or self.instance.vehicle_id:
            del form.fields["vehicle"]
        # Trip rows without a vehicle type yet (new rows) pre-select the job
        # vehicle's type; the user can change it per trip. Done here because
        # the job isn't attached to the form's instance until after __init__.
        vehicle = getattr(self.instance, "vehicle", None)
        if not form.instance.vehicle_type_id and vehicle and vehicle.vehicle_type_id:
            form.initial.setdefault("vehicle_type", vehicle.vehicle_type_id)
        # Rows added in the browser ("Add Trip") start on the vehicle's type too
        if vehicle and vehicle.vehicle_type_id:
            form.fields["vehicle_type"].widget.attrs["data-default"] = vehicle.vehicle_type_id
        if self.lock_existing and form.instance.pk:
            # The browser disables saved rows until Edit is selected. Keep the
            # Django fields enabled so the submit handler can post their values.
            form.locked = True
            for field in form.fields.values():
                field.widget.attrs["disabled"] = "disabled"
        return form


TripFormSet = inlineformset_factory(
    Job, Trip, form=TripForm, formset=BaseTripFormSet, extra=1, can_delete=True,
)


# -----------------------
# JOB EXPENSE FORM (single shared breakdown per Job)
# -----------------------
# A rental job's only expense heads (the vehicle, its driver, tolls etc. are the supplier's).
RENTAL_EXPENSE_FIELDS = ["trip_fare", "fuel", "weighbridge", "loading", "offloading"]


class JobExpenseForm(forms.ModelForm):
    class Meta:
        model = JobExpense
        fields = [
            "trip_fare", "toll_plaza", "food", "incentive", "mobile_expense", "challan",
            "tyre_expense", "service", "loading", "offloading", "weighbridge",
            "maintenance", "labor_charges", "fuel", "other", "remarks",
        ]
        widgets = {
            field: forms.NumberInput(attrs={"class": "form-control", "step": "0.01"})
            for field in [
                "trip_fare", "toll_plaza", "food", "incentive", "mobile_expense", "challan",
                "tyre_expense", "service", "loading", "offloading", "weighbridge",
                "maintenance", "labor_charges", "fuel", "other",
            ]
        }
        widgets["remarks"] = forms.Textarea(attrs={"class": "form-control", "rows": 2})

    def __init__(self, *args, rental=False, pool=False, **kwargs):
        super().__init__(*args, **kwargs)
        # Rental job: just its 5 heads (a monthly rental job's Trip Fare is on each
        # trip instead). Own vehicle: every head but Trip Fare.
        # (Fields left out keep whatever they already hold when the form is saved.)
        if rental:
            keep = [f for f in RENTAL_EXPENSE_FIELDS if not (pool and f == "trip_fare")]
        else:
            keep = [f for f in self.fields if f != "trip_fare"]
        for name in list(self.fields):
            if name not in keep:
                del self.fields[name]


# -----------------------
# JOB FUEL ENTRY FORM (multiple rows per Job)
# -----------------------
class JobFuelEntryForm(forms.ModelForm):
    class Meta:
        model = JobFuelEntry
        fields = ["supplier", "date", "product", "slip_number", "liters", "fuel_price"]
        widgets = {
            # type-to-filter, like the client / route boxes on the trips
            "supplier": forms.Select(attrs={
                "class": "form-select form-select-sm dropdown-search-select",
                "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Type supplier...", "data-empty-text": "No matching supplier"}),
            "date": forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
            "product": forms.Select(attrs={
                "class": "form-select form-select-sm dropdown-search-select",
                "data-match": "contains", "data-theme": "light",
                "data-placeholder": "Type product...", "data-empty-text": "No matching product"}),
            "slip_number": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Slip #"}),
            "liters": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01"}),
            "fuel_price": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Vendor.objects.filter(
            supplier_type__name="FUEL", is_active=True
        ).order_by("name")
        self.fields["supplier"].empty_label = "--- Select Fuel Supplier ---"
        self.fields["product"].queryset = FuelProduct.objects.all()
        self.fields["product"].empty_label = "--- Select Product ---"


JobFuelEntryFormSet = inlineformset_factory(
    Job, JobFuelEntry, form=JobFuelEntryForm, extra=1, can_delete=True,
)

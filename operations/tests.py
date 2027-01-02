import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from masters.models import City, Client, ClientRate, Route, StopoverRate, Vehicle, VehicleType
from .forms import TripForm
from .models import GeneratedInvoice, Job, Trip


class TripStopoverBillingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="operator")
        cls.client_account = Client.objects.create(name="Stopover client", has_stopover=True)
        cls.vehicle_type = VehicleType.objects.create(name="TEST 20FT")
        cls.vehicle = Vehicle.objects.create(vehicle_number="TEST-101", vehicle_type=cls.vehicle_type)
        cls.job = Job.objects.create(vehicle=cls.vehicle)
        cls.karachi = City.objects.create(name="Karachi", code="KHI", latitude=24, longitude=67)
        cls.other = City.objects.create(name="Hyderabad", code="HYD", latitude=25, longitude=68)
        cls.unselected = City.objects.create(name="Multan", code="MLT", latitude=30, longitude=71)
        cls.route = Route.objects.create(origin=cls.karachi, destination=cls.other, distance_km=160)
        ClientRate.objects.create(client=cls.client_account, route=cls.route, rate_type="FIXED", current_rate=Decimal(0), effective_date="2026-12-01")
        StopoverRate.objects.create(client=cls.client_account, vehicle_type=cls.vehicle_type, zone="KHI", amount=Decimal("1000"))
        StopoverRate.objects.create(client=cls.client_account, vehicle_type=cls.vehicle_type, zone="OTHER", amount=Decimal("3000"))

    def form(self, instance=None, **override):
        data = {
            "trip_date": "2026-12-30", "auto_times": "on",
            "client": str(self.client_account.pk), "route": str(self.route.pk),
            "vehicle_type": str(self.vehicle_type.pk), "weight": "4",
            "bilty_number": "MAIN-100", "stopover_city": str(self.karachi.pk),
            "extra_stopover_cities": [str(self.other.pk)],
            "stopover_bilty_numbers": json.dumps({str(self.karachi.pk): "B-KHI", str(self.other.pk): "B-HYD"}),
            "stopover_charges": "", "additional_charges": "0", "remarks": "",
        }
        data.update(override)
        if data.get("stopover_bilty_numbers") is None:
            data.pop("stopover_bilty_numbers", None)
        instance = instance or Trip(job=self.job, vehicle=self.vehicle)
        form = TripForm(data=data, instance=instance)
        del form.fields["vehicle"]
        return form

    def save_form(self, form):
        self.assertTrue(form.is_valid(), form.errors.as_json())
        return form.save()

    def test_client_route_options_are_distinct_and_scoped(self):
        other_client = Client.objects.create(name="Other customer")
        other_route = Route.objects.create(origin=self.karachi, destination=self.unselected, distance_km=500)
        ClientRate.objects.create(client=other_client, route=other_route, rate_type="FIXED", current_rate=Decimal(0), effective_date="2026-12-01")
        ClientRate.objects.create(client=self.client_account, route=self.route, rate_type="FIXED", current_rate=Decimal(0), effective_date="2026-12-20")
        self.client.force_login(self.user)
        page = self.client.get(reverse("job_edit", kwargs={"job_id": self.job.job_number}))
        self.assertEqual(json.loads(page.context["client_routes_json"]), {
            str(self.client_account.pk): [str(self.route.pk)],
            str(other_client.pk): [str(other_route.pk)],
        })
        wrong = self.form(route=str(other_route.pk))
        self.assertFalse(wrong.is_valid())
        self.assertIn("route", wrong.errors)

    def test_historical_route_remains_editable_and_empty_trip_unrestricted(self):
        trip = self.save_form(self.form())
        ClientRate.objects.filter(client=self.client_account, route=self.route).delete()
        self.assertTrue(self.form(instance=trip).is_valid())
        empty = self.form(empty_trip="on", client="", stopover_city="", extra_stopover_cities=[], stopover_bilty_numbers="", stopover_charges="")
        self.assertTrue(empty.is_valid(), empty.errors.as_json())

    def test_bilty_per_stop_and_total_persist(self):
        trip = self.save_form(self.form()); trip.refresh_from_db()
        self.assertEqual(trip.bilty_number, "MAIN-100")
        self.assertEqual(trip.stopover_bilty_numbers, {str(self.karachi.pk): "B-KHI", str(self.other.pk): "B-HYD"})
        self.assertEqual(trip.stopover_charges, Decimal("4000"))
        self.assertEqual(trip.freight, Decimal("4000"))

    def test_unselected_bilty_removed_and_duplicate_not_charged_twice(self):
        form = self.form(extra_stopover_cities=[str(self.karachi.pk), str(self.other.pk), str(self.other.pk)],
                         stopover_bilty_numbers=json.dumps({str(self.karachi.pk): "K", str(self.other.pk): "H", str(self.unselected.pk): "ignore"}))
        trip = self.save_form(form); trip.refresh_from_db()
        self.assertEqual(trip.stopover_charges, Decimal("4000"))
        self.assertEqual(trip.extra_stopover_cities.count(), 1)
        self.assertNotIn(str(self.unselected.pk), trip.stopover_bilty_numbers)

    def repeated_stops(self):
        return [
            {"city_id": str(self.other.pk), "bilty": "B-PEW-1"},
            {"city_id": str(self.other.pk), "bilty": "B-PEW-2"},
            {"city_id": str(self.unselected.pk), "bilty": "B-MLT"},
            {"city_id": str(self.other.pk), "bilty": "B-PEW-3"},
        ]

    def test_repeated_city_per_occurrence_saved_and_charged(self):
        stops = self.repeated_stops()
        trip = self.save_form(self.form(stopover_city=str(self.other.pk),
                extra_stopover_cities=[s["city_id"] for s in stops[1:]],
                stopover_bilty_numbers=json.dumps(stops)))
        trip.refresh_from_db()
        self.assertEqual(trip.stopover_bilty_numbers, stops)
        self.assertEqual(trip.stopover_charges, Decimal("12000"))
        self.assertEqual(trip.freight, Decimal("12000"))
        self.assertEqual(trip.stopover_names, "HYDERABAD, HYDERABAD, MULTAN, HYDERABAD")
        self.assertEqual(trip.bilty_number, "MAIN-100")
        revised = [stops[0], stops[2], stops[3]]
        trip = self.save_form(self.form(instance=trip, stopover_city=str(self.other.pk),
                extra_stopover_cities=[s["city_id"] for s in revised[1:]],
                stopover_bilty_numbers=json.dumps(revised)))
        trip.refresh_from_db()
        self.assertEqual(trip.stopover_bilty_numbers, revised)
        self.assertEqual(trip.stopover_charges, Decimal("9000"))

    def test_duplicate_stop_posted_through_job_sheet(self):
        self.client.force_login(self.user)
        url = reverse("job_edit", kwargs={"job_id": self.job.job_number})
        stops = self.repeated_stops()[:2]
        data = {"save_trips": "1", "trips-TOTAL_FORMS": "1", "trips-INITIAL_FORMS": "0",
                "trips-MIN_NUM_FORMS": "0", "trips-MAX_NUM_FORMS": "1000"}
        data.update({"trips-0-" + k: v for k, v in self.form(
                stopover_city=stops[0]["city_id"], extra_stopover_cities=[stops[1]["city_id"]],
                stopover_bilty_numbers=json.dumps(stops)).data.items()})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        trip = self.job.trips.get()
        self.assertEqual(trip.stopover_bilty_numbers, stops)
        self.assertEqual(trip.stopover_charges, Decimal("6000"))
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "B-PEW-1")
        self.assertContains(page, "B-PEW-2")

    def test_occurrence_payload_cannot_mismatch_city_or_erase_repeated_bilty(self):
        stops = self.repeated_stops()[:2]
        form = self.form(stopover_city=stops[0]["city_id"], extra_stopover_cities=[],
                         stopover_bilty_numbers=json.dumps(stops))
        self.assertFalse(form.is_valid())
        self.assertIn("stopover_bilty_numbers", form.errors)
        trip = self.save_form(self.form(stopover_city=stops[0]["city_id"],
                extra_stopover_cities=[stops[1]["city_id"]], stopover_bilty_numbers=json.dumps(stops)))
        stale = self.form(instance=trip)
        self.assertFalse(stale.is_valid())
        self.assertIn("stopover_bilty_numbers", stale.errors)

    def test_blank_additional_charges_defaults_to_zero(self):
        trip = self.save_form(self.form(additional_charges=""))
        self.assertEqual(trip.additional_charges, Decimal("0"))
        self.assertEqual(trip.freight, Decimal("4000"))

    def test_entered_additional_charges_still_bill_and_invalid_rejected(self):
        trip = self.save_form(self.form(additional_charges="750.50"))
        self.assertEqual(trip.additional_charges, Decimal("750.50"))
        self.assertEqual(trip.freight, Decimal("4750.50"))
        form = self.form(additional_charges="not-a-number")
        self.assertFalse(form.is_valid())
        self.assertIn("additional_charges", form.errors)

    def test_omitted_additional_charge_preserves_saved_amount(self):
        trip = self.save_form(self.form(additional_charges="500"))
        data = dict(self.form(instance=trip).data)
        data.pop("additional_charges")
        form = TripForm(data=data, instance=trip)
        del form.fields["vehicle"]
        trip = self.save_form(form)
        self.assertEqual(trip.additional_charges, Decimal("500"))
        trip = self.save_form(self.form(instance=trip, additional_charges=""))
        self.assertEqual(trip.additional_charges, Decimal("0"))

    def test_job_sheet_save_accepts_blank_additional_charge(self):
        self.client.force_login(self.user)
        data = {"save_trips": "1", "trips-TOTAL_FORMS": "1", "trips-INITIAL_FORMS": "0",
                "trips-MIN_NUM_FORMS": "0", "trips-MAX_NUM_FORMS": "1000"}
        data.update({"trips-0-" + key: value for key, value in self.form(additional_charges="").data.items()})
        response = self.client.post(reverse("job_edit", kwargs={"job_id": self.job.job_number}), data)
        self.assertEqual(response.status_code, 302)
        trip = self.job.trips.get()
        self.assertEqual(trip.additional_charges, Decimal("0"))
        self.assertEqual(trip.bilty_number, "MAIN-100")
        self.assertEqual(trip.stopover_bilty_numbers[str(self.karachi.pk)], "B-KHI")

    def test_save_complete_trip_with_partial_and_empty_new_rows(self):
        self.client.force_login(self.user)
        url = reverse("job_edit", kwargs={"job_id": self.job.job_number})
        data = {"save_trips": "1", "trips-TOTAL_FORMS": "3", "trips-INITIAL_FORMS": "0",
                "trips-MIN_NUM_FORMS": "0", "trips-MAX_NUM_FORMS": "1000"}
        data.update({"trips-0-" + k: v for k, v in self.form(additional_charges="").data.items()})
        data.update({"trips-1-trip_date": "2026-12-30", "trips-1-client": str(self.client_account.pk),
                     "trips-1-bilty_number": "DRAFT-ONLY", "trips-1-remarks": "Continue later",
                     "trips-2-trip_date": "2026-12-30", "trips-2-vehicle_type": str(self.vehicle_type.pk)})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.job.trips.count(), 1)
        trip = self.job.trips.get()
        self.assertEqual(trip.bilty_number, "MAIN-100")
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "DRAFT-ONLY")
        draft_formset = page.context["trip_formset"]
        self.assertEqual(len(draft_formset.extra_forms), 2)
        self.assertEqual(draft_formset.extra_forms[0].initial["bilty_number"], "DRAFT-ONLY")
        # Completing the draft later saves precisely that row, not the prior trip twice.
        data = {"save_trips": "1", "trips-TOTAL_FORMS": "3", "trips-INITIAL_FORMS": "1",
                "trips-MIN_NUM_FORMS": "0", "trips-MAX_NUM_FORMS": "1000"}
        data.update({"trips-0-" + k: v for k, v in self.form(instance=trip).data.items()})
        data["trips-0-id"] = str(trip.pk)
        data.update({"trips-1-" + k: v for k, v in self.form(bilty_number="DRAFT-ONLY").data.items()})
        data["trips-2-trip_date"] = "2026-12-30"
        result = self.client.post(url, data)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.job.trips.count(), 2)
        self.assertTrue(self.job.trips.filter(bilty_number="DRAFT-ONLY").exists())

    def test_complete_but_invalid_trip_is_not_silently_accepted(self):
        self.client.force_login(self.user)
        url = reverse("job_edit", kwargs={"job_id": self.job.job_number})
        data = {"save_trips": "1", "trips-TOTAL_FORMS": "1", "trips-INITIAL_FORMS": "0",
                "trips-MIN_NUM_FORMS": "0", "trips-MAX_NUM_FORMS": "1000"}
        data.update({"trips-0-" + k: v for k, v in self.form(additional_charges="bad").data.items()})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("additional_charges", response.context["trip_formset"].forms[0].errors)
        self.assertEqual(self.job.trips.count(), 0)

    def test_blank_extra_stop_rows_do_not_block_save(self):
        trip = self.save_form(self.form(extra_stopover_cities=["", str(self.other.pk), ""]))
        self.assertEqual(trip.extra_stopover_cities.count(), 1)
        self.assertEqual(trip.stopover_charges, Decimal("4000"))
        invalid = self.form(extra_stopover_cities=["", "not-a-city"])
        self.assertFalse(invalid.is_valid())
        self.assertIn("extra_stopover_cities", invalid.errors)

    def test_no_stopover_and_blank_optional_fields_save(self):
        trip = self.save_form(self.form(stopover_city="", extra_stopover_cities=[""], stopover_bilty_numbers="",
                                        stopover_charges="", additional_charges="", bilty_number="", remarks=""))
        self.assertEqual(trip.stopover_charges, Decimal(0))
        self.assertEqual(trip.additional_charges, Decimal(0))
        self.assertFalse(trip.stopover_city_id)
        self.assertFalse(trip.extra_stopover_cities.exists())

    def test_edit_and_remove_a_stop(self):
        trip = self.save_form(self.form())
        trip = self.save_form(self.form(instance=trip, extra_stopover_cities=[]))
        trip.refresh_from_db()
        self.assertEqual(trip.stopover_bilty_numbers, {str(self.karachi.pk): "B-KHI"})
        self.assertEqual(trip.stopover_charges, Decimal("1000"))

    def test_old_browser_post_preserves_existing_map(self):
        trip = self.save_form(self.form())
        trip = self.save_form(self.form(instance=trip, stopover_bilty_numbers=None))
        trip.refresh_from_db()
        self.assertEqual(trip.stopover_bilty_numbers[str(self.other.pk)], "B-HYD")

    def test_invalid_bilty_rejected(self):
        form = self.form(stopover_bilty_numbers=json.dumps({str(self.karachi.pk): "X" * 51}))
        self.assertFalse(form.is_valid())
        self.assertIn("stopover_bilty_numbers", form.errors)

    def test_missing_configured_amount_requires_manual_total(self):
        StopoverRate.objects.filter(client=self.client_account, zone="OTHER").delete()
        form = self.form()
        self.assertFalse(form.is_valid())
        self.assertIn("stopover_charges", form.errors)
        trip = self.save_form(self.form(stopover_charges="5500"))
        self.assertEqual(trip.stopover_charges, Decimal("5500"))

    def test_new_trip_stopover_fields_start_collapsed(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("job_edit", kwargs={"job_id": self.job.job_number}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'stopover-fields" style="display:none"')
        self.assertContains(response, 'aria-expanded="false" title="Add a stopover city"')
        self.assertContains(response, 'Add stop</button>')

    def test_saved_job_sheet_renders_bilty_map_and_pricing(self):
        trip = self.save_form(self.form())
        self.client.force_login(self.user)
        response = self.client.get(reverse("job_edit", kwargs={"job_id": self.job.job_number}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Stopover Bilty #")
        self.assertContains(response, "Stopover Tariff")
        self.assertContains(response, "Defined Route &amp; Stopover Rate Suggestions")
        html = response.content.decode()
        self.assertLess(html.index("Existing Stopover Charges"), html.index("Defined Route &amp; Stopover Rate Suggestions"))
        self.assertContains(response, 'data-origin="%s"' % self.karachi.pk)
        self.assertContains(response, 'data-destination="%s"' % self.other.pk)
        self.assertContains(response, "B-KHI")
        self.assertContains(response, "B-HYD")
        self.assertContains(response, 'id="trip-%s"' % trip.pk)
        saved_html = html.split('id="trip-%s"' % trip.pk, 1)[1].split('id="next-trip"', 1)[0]
        self.assertIn('stopover-fields">', saved_html)
        self.assertNotIn('stopover-fields" style="display:none"', saved_html)



class VoyageRegisterSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from masters.models import Vendor
        cls.user = get_user_model().objects.create_user(username="voyage-operator")
        vehicle_type = VehicleType.objects.create(name="SEARCH TEST")
        cls.own = Vehicle.objects.create(vehicle_number="AB-238", vehicle_type=vehicle_type, vehicle_mode="OWN")
        cls.rental = Vehicle.objects.create(vehicle_number="XY-777", vehicle_type=vehicle_type, vehicle_mode="RENTAL")
        cls.active = Job.objects.create(vehicle=cls.own)
        cls.pool = Job.objects.create(rental_pool=True, rental_supplier=Vendor.objects.create(name="Search Supplier"))
        cls.completed = Job.objects.create(vehicle=cls.rental, status="completed")
        origin = City.objects.create(name="Search Origin", code="SO", latitude=24, longitude=67)
        destination = City.objects.create(name="Search Destination", code="SD", latitude=25, longitude=68)
        route = Route.objects.create(origin=origin, destination=destination, distance_km=10)
        Trip.objects.create(job=cls.pool, vehicle=cls.rental, route=route, trip_date="2026-12-30", empty_trip=True)

    def test_register_emits_searchable_job_vehicle_and_rental_vehicle(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("job_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-job-number="%s"' % self.active.job_number)
        self.assertContains(response, 'data-job-code="%s"' % self.active.job_code)
        self.assertContains(response, 'data-search-vehicles="AB-238"')
        self.assertContains(response, 'data-search-vehicles="|XY-777"')
        self.assertContains(response, 'data-search-supplier="SEARCH SUPPLIER"')
        self.assertNotContains(response, 'data-job-number="%s"' % self.completed.job_number)
        self.assertContains(response, 'id="voyageSearchScript"')

    def test_query_persists_with_fleet_and_sort(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("job_list"), {"q": "238", "fleet_mode": "OWN", "sort_by": "job_number", "order": "asc"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["search_query"], "238")
        self.assertContains(response, 'value="238"')
        self.assertContains(response, 'data-job-number="%s"' % self.active.job_number)
        self.assertNotContains(response, 'data-job-number="%s"' % self.pool.job_number)


class InvoiceCancelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="invoice-operator")
        cls.account = Client.objects.create(name="Invoice test customer")
        cls.other_account = Client.objects.create(name="Other invoice customer")
        cls.live = GeneratedInvoice.objects.create(client=cls.account, invoice_no="TEST-INV-001")
        cls.other = GeneratedInvoice.objects.create(client=cls.other_account, invoice_no="TEST-INV-002")
        cls.cancelled = GeneratedInvoice.objects.create(client=cls.account, invoice_no="TEST-INV-003", status="CANCELLED")

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("invoice_cancel")

    def test_get_renders_live_invoices_without_mutating_them(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "operations/invoice_cancel.html")
        self.assertContains(response, self.live.invoice_no)
        self.assertContains(response, self.other.invoice_no)
        self.assertNotContains(response, self.cancelled.invoice_no)
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, "DRAFT")

    def test_get_filters_by_client_and_number(self):
        response = self.client.get(self.url, {"client": self.account.pk, "q": "TEST-INV-001"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["invoices"]), [self.live])

    def test_post_requires_confirmation_and_only_cancels_visible_invoices(self):
        response = self.client.post(self.url, {"invoice": [self.live.pk], "confirm": "NO"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, "DRAFT")
        response = self.client.post(self.url, {"invoice": [self.live.pk, self.other.pk],
                                              "client": self.account.pk, "confirm": "CANCEL"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.live.refresh_from_db(); self.other.refresh_from_db()
        self.assertEqual(self.live.status, "CANCELLED")
        self.assertEqual(self.other.status, "DRAFT")
        self.assertEqual(list(response.context["invoices"]), [])

    def test_pending_invoice_page_still_renders(self):
        response = self.client.get(reverse("invoice_pending"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "operations/invoice_pending.html")

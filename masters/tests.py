from datetime import date
from decimal import Decimal
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import City, Client, ClientRate, ClientSubCategory, Route, FuelProduct, Vendor, VendorFuelPrice


class RouteOptionsParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.select_id = None
        self.options = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.select_id = attrs.get("id")
        elif tag == "option" and self.select_id and attrs.get("value"):
            self.options.setdefault(self.select_id, set()).add(attrs["value"])

    def handle_endtag(self, tag):
        if tag == "select":
            self.select_id = None


class ClientRateAvailableRoutesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="test-operator")
        cls.first = Client.objects.create(name="Client A")
        cls.second = Client.objects.create(name="Client B")
        origin = City.objects.create(name="Origin", code="ORG", latitude=0, longitude=0)
        destinations = [
            City.objects.create(name=name, code=code, latitude=0, longitude=0)
            for name, code in [("Alpha", "AAA"), ("Beta", "BBB"), ("Gamma", "CCC")]
        ]
        cls.route_a, cls.route_b, cls.route_c = [
            Route.objects.create(origin=origin, destination=destination, distance_km=10)
            for destination in destinations
        ]
        cls.rate_a = cls.create_rate(cls.first, cls.route_a, date(2026, 12, 16))
        cls.rate_a_later = cls.create_rate(cls.first, cls.route_a, date(2026, 12, 17))
        cls.create_rate(cls.second, cls.route_b, date(2026, 12, 16))

    @staticmethod
    def create_rate(client, route, effective_date):
        return ClientRate.objects.create(
            client=client, route=route, effective_date=effective_date,
            current_fuel_price=Decimal("300"), current_rate=Decimal("1000"),
            effective_percent=Decimal("50"), updated_fuel_price=Decimal("300"),
        )

    def setUp(self):
        self.client.force_login(self.user)

    def get_options(self, client):
        response = self.client.get(reverse("client_rates", args=[client.pk]))
        self.assertEqual(response.status_code, 200)
        parser = RouteOptionsParser()
        parser.feed(response.content.decode())
        return response, parser.options

    def test_add_picker_includes_previously_used_routes_for_standard_client(self):
        response, options = self.get_options(self.first)
        all_routes = {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)}
        self.assertEqual(options["id_route"], all_routes)
        self.assertEqual(options["editRoute"], all_routes)
        self.assertEqual(len(response.context["rates"]), 2)
        self.assertContains(response, "routeOptionAvailable")

    def test_another_client_has_independent_picker(self):
        _, options = self.get_options(self.second)
        self.assertEqual(options["id_route"], {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)})

    def test_route_remains_available_when_historical_rates_are_deleted(self):
        self.rate_a.delete()
        _, options = self.get_options(self.first)
        self.assertIn(str(self.route_a.pk), options["id_route"])
        self.rate_a_later.delete()
        _, options = self.get_options(self.first)
        self.assertEqual(options["id_route"], {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)})

    def test_standard_client_can_add_independent_rates_but_not_exact_duplicate(self):
        from .models import VehicleType
        fuel = FuelProduct.objects.create(name="TEST DIESEL")
        pso = Vendor.objects.create(name="PSO")
        VendorFuelPrice.objects.create(vendor=pso, product=fuel, fuel_price=Decimal("300"), effective_date=date(2026, 12, 16))
        first_vehicle = VehicleType.objects.create(name="TEST 20FT DRY")
        second_vehicle = VehicleType.objects.create(name="TEST 24FT DRY")
        payload = {
            "route": self.route_a.pk, "fuel_product": fuel.pk, "vehicle_type": first_vehicle.pk,
            "weight_tons": "9", "current_rate": "1500", "current_fuel_price": "300",
            "effective_percent": "50", "updated_fuel_price": "300", "effective_date": "2026-12-16",
        }
        url = reverse("client_rates", args=[self.first.pk])
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        duplicate = self.client.post(url, payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, "exists on this date")
        payload["vehicle_type"] = second_vehicle.pk
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        payload["weight_tons"] = "10"
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        payload["effective_date"] = "2026-12-18"
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(ClientRate.objects.filter(client=self.first, route=self.route_a, fuel_product=fuel).count(), 4)

    def test_edit_existing_route_still_saves(self):
        response = self.client.post(reverse("client_rate_edit", args=[self.first.pk, self.rate_a.pk]), {
            "route": self.route_a.pk, "current_fuel_price": "300", "current_rate": "1250",
            "effective_percent": "50", "updated_fuel_price": "300", "effective_date": "2026-12-16",
        })
        self.assertEqual(response.status_code, 302)
        self.rate_a.refresh_from_db()
        self.assertEqual(self.rate_a.current_rate, Decimal("1250"))
        self.assertEqual(self.rate_a.route_id, self.route_a.pk)


    def test_subcategory_client_route_remains_available_across_independent_rates(self):
        self.first.has_sub_categories = True
        self.first.save(update_fields=["has_sub_categories"])
        first_sub = ClientSubCategory.objects.create(client=self.first, name="First unit")
        second_sub = ClientSubCategory.objects.create(client=self.first, name="Second unit")
        self.rate_a.sub_category = first_sub
        self.rate_a.save(update_fields=["sub_category"])
        response, options = self.get_options(self.first)
        self.assertEqual(options["id_route"], {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)})
        self.assertContains(response, "routeOptionAvailable")
        self.assertContains(response, "routeSearchCodes")
        fuel = FuelProduct.objects.create(name="TEST DIESEL")
        pso = Vendor.objects.create(name="PSO")
        VendorFuelPrice.objects.create(vendor=pso, product=fuel, fuel_price=Decimal("300"), effective_date=date(2026, 12, 16))
        payload = {
            "sub_category": second_sub.pk, "rate_type": "AUTO", "fuel_product": fuel.pk,
            "route": self.route_a.pk, "current_fuel_price": "300", "current_rate": "1500",
            "effective_percent": "50", "updated_fuel_price": "300", "effective_date": "2026-12-16",
        }
        url = reverse("client_rates", args=[self.first.pk])
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertTrue(ClientRate.objects.filter(client=self.first, sub_category=second_sub, route=self.route_a).exists())
        duplicate = self.client.post(url, payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, "exists on this date")
        payload["effective_date"] = "2026-12-18"
        self.assertEqual(self.client.post(url, payload).status_code, 302)


    def test_new_fuel_baseline_is_readonly_and_server_uses_dated_pso_price(self):
        from .forms import ClientRateForm
        fuel = FuelProduct.objects.create(name="TEST DIESEL")
        pso = Vendor.objects.create(name="PSO")
        VendorFuelPrice.objects.create(vendor=pso, product=fuel, fuel_price=Decimal("341"), effective_date=date(2026, 12, 1))
        VendorFuelPrice.objects.create(vendor=pso, product=fuel, fuel_price=Decimal("313"), effective_date=date(2026, 12, 22))
        url = reverse("client_rates", args=[self.first.pk])
        self.assertTrue(ClientRateForm(client=self.first).fields["current_fuel_price"].widget.attrs["readonly"])
        payload = {"route": self.route_b.pk, "fuel_product": fuel.pk, "current_fuel_price": "999",
                   "current_rate": "2000", "effective_percent": "50", "updated_fuel_price": "341",
                   "effective_date": "2026-12-01"}
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        entry = ClientRate.objects.get(client=self.first, route=self.route_b)
        self.assertEqual(entry.current_fuel_price, Decimal("341"))
        self.assertFalse(ClientRateForm(instance=entry, client=self.first).fields["current_fuel_price"].widget.attrs.get("readonly"))
        payload["effective_date"] = "2026-12-23"
        payload["updated_fuel_price"] = "313"
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        revision = ClientRate.objects.get(client=self.first, route=self.route_b, effective_date=date(2026, 12, 23))
        self.assertEqual(revision.current_fuel_price, Decimal("341"))
        self.assertEqual(revision.updated_fuel_price, Decimal("313"))
        payload["route"] = self.route_c.pk
        payload["effective_date"] = "2026-11-30"
        no_price = self.client.post(url, payload)
        self.assertEqual(no_price.status_code, 200)
        self.assertFalse(ClientRate.objects.filter(client=self.first, route=self.route_c).exists())
        self.assertContains(no_price, "Select a Fuel Product with a PSO price")
        payload["effective_date"] = "2026-12-23"
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(ClientRate.objects.get(client=self.first, route=self.route_c).current_fuel_price, Decimal("313"))

from datetime import date
from decimal import Decimal
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import City, Client, ClientRate, ClientSubCategory, Route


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

    def test_add_picker_excludes_only_current_clients_used_routes(self):
        response, options = self.get_options(self.first)
        self.assertEqual(options["id_route"], {str(self.route_b.pk), str(self.route_c.pk)})
        self.assertEqual(options["editRoute"], {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)})
        self.assertEqual(len(response.context["rates"]), 2)

    def test_another_client_has_independent_picker(self):
        _, options = self.get_options(self.second)
        self.assertEqual(options["id_route"], {str(self.route_a.pk), str(self.route_c.pk)})

    def test_route_returns_only_when_last_rate_for_client_is_deleted(self):
        self.rate_a.delete()
        _, options = self.get_options(self.first)
        self.assertNotIn(str(self.route_a.pk), options["id_route"])
        self.rate_a_later.delete()
        _, options = self.get_options(self.first)
        self.assertEqual(options["id_route"], {str(r.pk) for r in (self.route_a, self.route_b, self.route_c)})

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
        payload = {
            "sub_category": second_sub.pk, "rate_type": "AUTO",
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

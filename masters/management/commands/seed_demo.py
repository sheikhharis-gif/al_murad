"""Fill an EMPTY database with made-up sample data for the public demo.

Nothing here is real: company names, people, CNICs, phone numbers and
vehicle numbers are invented. It refuses to run on a database that already
has clients or vehicles, so it can never mix into live data.

    python manage.py seed_demo

The demo sign-in comes from DEMO_USERNAME / DEMO_PASSWORD (environment or
/app/.env); without a password no sign-in is created.
"""
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from masters.models import (
    City, Client, ClientRate, ClientType, FuelProduct, Province, Route, Staff,
    StopoverRate, Vehicle, VehicleType, Vendor, VendorFuelPrice, Wheeler,
)
from operations.models import Job, Trip

CITIES = [  # name, code, lat, lon, province code
    ("KARACHI", "KHI", "24.860700", "67.001100", "SINDH"),
    ("HYDERABAD", "HYD", "25.396000", "68.377300", "SINDH"),
    ("SUKKUR", "SUK", "27.705200", "68.857400", "SINDH"),
    ("MULTAN", "MUX", "30.157500", "71.524900", "PUNJAB"),
    ("FAISALABAD", "FSD", "31.450400", "73.135000", "PUNJAB"),
    ("LAHORE", "LHE", "31.549700", "74.343600", "PUNJAB"),
    ("ISLAMABAD", "ISB", "33.684400", "73.047900", "ICT"),
    ("PESHAWAR", "PEW", "34.015100", "71.524900", "KPK"),
    ("QUETTA", "UET", "30.183800", "66.999800", "BALOCHISTAN"),
    ("HUB", "HUB", "25.049000", "66.881000", "BALOCHISTAN"),
]
ROUTES = [  # from, to, km, hours
    ("KHI", "HYD", 165, 3), ("KHI", "SUK", 470, 9), ("KHI", "MUX", 900, 16),
    ("KHI", "FSD", 1150, 20), ("KHI", "LHE", 1230, 22), ("KHI", "ISB", 1420, 26),
    ("KHI", "PEW", 1550, 28), ("KHI", "UET", 690, 13), ("HUB", "KHI", 40, 1.5),
    ("LHE", "KHI", 1230, 22), ("ISB", "KHI", 1420, 26), ("MUX", "KHI", 900, 16),
]
CLIENTS = [
    "Sunrise Foods (Pvt) Ltd", "Crescent Beverages", "Blue Valley Dairy",
    "Metro Pharma Distribution", "Green Field Agro", "Northstar Textiles",
    "Coastal Cold Chain", "Prime Consumer Goods",
]
FIRST = ["Ahmed", "Bilal", "Faisal", "Hamza", "Imran", "Junaid", "Kamran", "Naveed",
         "Omer", "Qasim", "Rizwan", "Saad", "Tariq", "Usman", "Waqas", "Zubair"]
LAST = ["Khan", "Ali", "Hussain", "Raza", "Iqbal", "Shah", "Akhtar", "Butt", "Malik", "Javed"]
TYPES = ["14FT DRY", "16FT DRY", "18FT DRY", "20FT DRY", "20FT REEFER", "22FT DRY", "24FT DRY", "40FT DRY"]
WEIGHT = {"14FT DRY": 4, "16FT DRY": 5, "18FT DRY": 6, "20FT DRY": 8, "20FT REEFER": 8,
          "22FT DRY": 10, "24FT DRY": 12, "40FT DRY": 25}


class Command(BaseCommand):
    help = "Fill an empty database with made-up demo data."

    def add_arguments(self, parser):
        parser.add_argument("--user-only", action="store_true",
                            help="Only create/update the demo sign-in from DEMO_USERNAME / DEMO_PASSWORD.")

    def handle(self, *args, **opts):
        if not settings.DEMO_MODE:
            raise CommandError("seed_demo only runs on the demo copy (DEMO_MODE=1).")
        if opts["user_only"]:
            self._demo_user()
            return
        if Client.objects.exists() or Vehicle.objects.exists():
            raise CommandError("This database already has clients/vehicles - seed_demo only runs on an empty one.")
        rnd = random.Random(2026)
        today = timezone.localdate()
        with transaction.atomic():
            self._seed(rnd, today)
        self._demo_user()
        self.stdout.write(self.style.SUCCESS("Demo data created."))

    def _seed(self, rnd, today):
        provinces = {p.code.upper(): p for p in Province.objects.all()}

        def province(code):
            for key, p in provinces.items():
                if key.startswith(code[:3]):
                    return p
            return None

        cities = {}
        for name, code, lat, lon, prov in CITIES:
            p = province(prov)
            city = City.objects.create(name=name, code=code, latitude=D(lat), longitude=D(lon),
                                       province=p.code if p else "")
            cities[code] = city
        routes = [Route.objects.create(origin=cities[a], destination=cities[b], distance_km=km,
                                       tt_hours=D(str(h))) for a, b, km, h in ROUTES]

        # PSO prices for the last ~4 months, changing every couple of weeks.
        pso = Vendor.objects.create(name="PSO")
        products = list(FuelProduct.objects.all())
        base = {p.id: D("290") + D(i * 25) for i, p in enumerate(products)}
        day = today - timedelta(days=120)
        while day <= today:
            for p in products:
                base[p.id] += D(rnd.randint(-6, 6))
                VendorFuelPrice.objects.create(vendor=pso, product=p, fuel_price=base[p.id], effective_date=day)
            day += timedelta(days=rnd.randint(10, 16))
        diesel = products[0]

        vtypes = [VehicleType.objects.get_or_create(name=n)[0] for n in TYPES]
        wheelers = list(Wheeler.objects.all())
        ctype = ClientType.objects.first() or ClientType.objects.create(name="CORPORATE")

        # Drivers
        staff = []
        for i in range(24):
            staff.append(Staff.objects.create(
                name=f"{rnd.choice(FIRST)} {rnd.choice(LAST)}".upper(),
                father_name=f"{rnd.choice(FIRST)} {rnd.choice(LAST)}".upper(),
                address="DEMO ADDRESS, KARACHI",
                mobile1=f"0300-00{i:05d}",
                cnic=f"00000-{1000000 + i:07d}-{i % 10}",
                cnic_expiry=today + timedelta(days=rnd.randint(-20, 900)),
                joining_date=today - timedelta(days=rnd.randint(60, 1500)),
            ))

        # Vehicles (made-up "DMO-" numbers), some permits expiring soon for the alerts.
        vehicles = []
        for i in range(30):
            vt = vtypes[i % len(vtypes)]
            v = Vehicle.objects.create(
                vehicle_number=f"DMO-{101 + i:03d}",
                vehicle_type=vt,
                wheeler=rnd.choice(wheelers) if wheelers else None,
                fuel_type=diesel,
                driver=staff[i % len(staff)],
                model_year=rnd.randint(2015, 2024),
                current_location=cities["KHI"],
                starting_km=rnd.randint(50000, 300000),
                sindh_permit_expiry=today + timedelta(days=rnd.randint(-5, 300)),
                fitness_expiry_sindh=today + timedelta(days=rnd.randint(3, 365)),
            )
            v.current_km = v.starting_km
            v.save(update_fields=["current_km"])
            vehicles.append(v)

        # Clients with fuel-linked rates on each route / vehicle type.
        start = today - timedelta(days=120)
        clients = []
        for name in CLIENTS:
            c = Client.objects.create(name=name.upper(), client_type=ctype, has_stopover=rnd.random() < 0.5)
            clients.append(c)
            fuel_then = VendorFuelPrice.objects.filter(product=diesel, effective_date__lte=start).order_by("-effective_date").first()
            for route in rnd.sample(routes, 6):
                for vt in rnd.sample(vtypes, 4):
                    cost = D(route.distance_km) * D(rnd.randint(55, 75)) * (D(WEIGHT[vt.name]) / 8 + D("0.6"))
                    cost = cost.quantize(D("1"))
                    ClientRate(
                        client=c, rate_type="AUTO", route=route, fuel_product=diesel, vehicle_type=vt,
                        weight_tons=D(WEIGHT[vt.name]), current_fuel_price=fuel_then.fuel_price,
                        current_rate=cost, effective_percent=D(rnd.choice([40, 50, 60])),
                        updated_fuel_price=fuel_then.fuel_price, effective_date=start,
                    ).save()
            if c.has_stopover:
                for vt in vtypes[:4]:
                    StopoverRate.objects.create(client=c, vehicle_type=vt, zone="KHI", amount=D(rnd.choice([2000, 2500, 3000])))

        # Jobs with 1-3 trips each over the last ~3 months.
        rates = list(ClientRate.objects.select_related("route", "vehicle_type"))
        for n in range(60):
            v = rnd.choice(vehicles)
            jdate = today - timedelta(days=rnd.randint(0, 90))
            job = Job.objects.create(vehicle=v, job_date=jdate, trip_advance=D(rnd.choice([0, 5000, 10000, 20000])))
            usable = [r for r in rates if r.vehicle_type_id == v.vehicle_type_id] or rates
            for k in range(rnd.randint(1, 3)):
                r = rnd.choice(usable)
                tdate = min(jdate + timedelta(days=k * 2), today)
                dep = timezone.make_aware(datetime.combine(tdate, time(rnd.randint(6, 20))))
                Trip.objects.create(
                    job=job, client_id=r.client_id, route=r.route, trip_date=tdate,
                    vehicle_type=v.vehicle_type, weight=r.weight_tons,
                    rate_vehicle_type=r.vehicle_type, rate_weight=r.weight_tons,
                    bilty_number=f"BLT-{rnd.randint(10000, 99999)}",
                    reached_at=dep - timedelta(hours=2), departed_at=dep,
                    arrived_at=dep + timedelta(hours=float(r.route.tt_hours or 10)),
                )
            if jdate < today - timedelta(days=10) and rnd.random() < 0.6:
                job.status = "completed"
                job.completion_date = timezone.make_aware(datetime.combine(jdate + timedelta(days=6), time(18)))
                job.save()

    def _demo_user(self):
        username = settings.DEMO_SETTINGS.get("DEMO_USERNAME") or "demo"
        password = settings.DEMO_SETTINGS.get("DEMO_PASSWORD")
        if not password:
            self.stdout.write("No DEMO_PASSWORD set - no demo sign-in created.")
            return
        user, _ = User.objects.get_or_create(username=username)
        user.is_staff = user.is_superuser = True
        user.set_password(password)
        user.save()
        self.stdout.write(f"Demo sign-in '{username}' ready.")

from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView

from .login_throttle import ThrottledLoginView

urlpatterns = [
    # Both sign-in pages go through the one that limits password guessing.
    path("admin/login/", RedirectView.as_view(url="/accounts/login/", query_string=True)),
    path("admin/", admin.site.urls),
    path("accounts/login/", ThrottledLoginView.as_view(), name="login"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("operations.urls")),
    path("expenses/", include("masters.urls")),
]

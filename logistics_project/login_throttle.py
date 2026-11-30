"""Sign-in page that blocks password guessing.

After MAX_FAILS wrong passwords for one username (from anywhere), or
MAX_FAILS_PER_IP wrong passwords from one address (any usernames), sign-in is
refused for LOCK_SECONDS. A successful sign-in clears that username's count.
Counts live in the shared file cache, so all gunicorn workers see them.
"""
from django.contrib.auth.views import LoginView
from django.core.cache import cache

MAX_FAILS = 5
MAX_FAILS_PER_IP = 20
LOCK_SECONDS = 15 * 60


def _client_ip(request):
    # Behind Cloudflare the visitor's address arrives in CF-Connecting-IP.
    return (request.META.get("HTTP_CF_CONNECTING_IP")
            or request.META.get("REMOTE_ADDR") or "unknown")


def _bump(key):
    if not cache.add(key, 1, LOCK_SECONDS):
        try:
            cache.incr(key)
        except ValueError:  # expired between add() and incr()
            cache.set(key, 1, LOCK_SECONDS)


class ThrottledLoginView(LoginView):
    def _keys(self):
        username = (self.request.POST.get("username") or "").strip().lower()
        return f"login-fail-user:{username}", f"login-fail-ip:{_client_ip(self.request)}"

    def _locked(self):
        user_key, ip_key = self._keys()
        return (cache.get(user_key, 0) >= MAX_FAILS
                or cache.get(ip_key, 0) >= MAX_FAILS_PER_IP)

    def post(self, request, *args, **kwargs):
        if self._locked():
            form = self.get_form()
            context = self.get_context_data(form=form, login_locked=True)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        for key in self._keys():
            _bump(key)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._keys()[0])
        return super().form_valid(form)

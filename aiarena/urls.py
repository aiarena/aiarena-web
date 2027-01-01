"""aiarena URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.conf.urls import include
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.sitemaps.views import sitemap
from django.urls import path, re_path
from django.views.generic.base import TemplateView

import private_storage.urls
from drf_yasg import openapi
from drf_yasg.views import get_schema_view
from rest_framework import permissions

from aiarena.frontend import views as core_views
from aiarena.sitemaps import (
    AuthorSitemap,
    BotSitemap,
    CompetitionSitemap,
    StaticViewSitemap,
)


sitemaps = {
    "static": StaticViewSitemap,
    "bots": BotSitemap,
    "authors": AuthorSitemap,
    "competitions": CompetitionSitemap,
}

schema_view = get_schema_view(
    openapi.Info(
        title="AI Arena API",
        default_version="v1",
        description="AI-Arena API Swagger Documentation",
        terms_of_service="https://aiarena.net/",
        contact=openapi.Contact(email="staff@aiarena.net"),
        license=openapi.License(name="GPLv3"),
    ),
    public=True,
    permission_classes=(permissions.AllowAny,),
)

urlpatterns = [  # todo: replace usage of url with path for all these
    path("health-check/", core_views.health_check, name="health_check"),
    path("health-check-with-db/", core_views.health_check_with_db, name="health_check_with_db"),
    path("500/", core_views.http_500),
    path("select2/", include("django_select2.urls")),
    path("admin/doc/", include("django.contrib.admindocs.urls")),
    path("admin/", admin.site.urls),
    path(
        "management/statistics/",
        core_views.frontend,
        name="management_statistics",
    ),
    path(
        "management/competitions/",
        core_views.frontend,
        name="management_competitions",
    ),
    # Account pages render in the SPA and talk to the account GraphQL mutations.
    # Paths and names match the old django-registration / django.contrib.auth
    # views, so links already sent in emails keep working.
    path("accounts/login/", core_views.frontend, name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/register/", core_views.frontend, name="registration_register"),
    path("accounts/register/complete/", core_views.frontend, name="registration_complete"),
    # `resend/`, `pending/` and `expired/` must precede the `<activation_key>` catch.
    path("accounts/activate/resend/", core_views.frontend, name="registration_resend_activation"),
    path("accounts/activate/pending/", core_views.frontend, name="registration_not_activated"),
    path("accounts/activate/expired/", core_views.frontend, name="registration_expired"),
    path("accounts/activate/<activation_key>/", core_views.frontend, name="registration_activate"),
    path("accounts/password_reset/", core_views.frontend, name="password_reset"),
    path("accounts/reset/<uidb64>/<token>/", core_views.frontend, name="password_reset_confirm"),
    path("accounts/password_change/", core_views.frontend, name="password_change"),
    path("", core_views.frontend, name="home"),
    path("api/", include("aiarena.api.urls")),
    path("graphql/", core_views.CustomGraphQLView.as_view(graphiql=True), name="graphql"),
    path("developers/", core_views.frontend, name="developers"),
    path("results/", core_views.frontend, name="results"),
    path("arenaclients/", core_views.frontend, name="arenaclients"),
    path("arenaclients/<int:pk>/", core_views.frontend, name="arenaclient"),
    path("match-queue/", core_views.frontend, name="match_queue"),
    path("stream/", TemplateView.as_view(template_name="stream.html"), name="stream"),
    path("bots/", core_views.frontend, name="bots"),
    path("bots/downloadable/", core_views.BotDownloadableList.as_view(), name="bots_downloadable"),
    path("bots/<int:pk>/", core_views.frontend, name="bot"),
    path("bots/<int:pk>/edit/", core_views.BotUpdate.as_view(), name="bot_edit"),
    path("bots/<int:pk>/bot_zip", core_views.BotZipDownloadView.as_view(), name="bot_zip_download"),
    path("bots/<int:pk>/bot_data", core_views.BotDataDownloadView.as_view(), name="bot_data_download"),
    path("bots/<int:pk>/competitions/", core_views.CompetitionParticipationList.as_view(), name="bot_competitions"),
    path(
        "bots/<int:bot_id>/competitions/<int:pk>",
        core_views.CompetitionParticipationUpdate.as_view(),
        name="bot_competition_edit",
    ),
    path("match-logs/<int:pk>/", core_views.MatchLogDownloadView.as_view(), name="match_log_download"),
    path("authors/", core_views.frontend, name="authors"),
    path("authors/<int:pk>/", core_views.frontend, name="author"),
    # path('rounds/', core_views.RoundList.as_view(), name='rounds'), # todo
    path("rounds/<int:pk>/", core_views.frontend, name="round"),
    path("matches/<int:pk>/", core_views.frontend, name="match"),
    path("competitions/", core_views.frontend, name="competitions"),
    path("competitions/<int:pk>/", core_views.frontend, name="competition"),
    path("competitions/stats/<int:pk>/", core_views.frontend, name="competition_stats_root"),
    # Named entries for each stats tab so they're reversible by name (e.g. from an email).
    # The SPA renders these via nested react-router; the <path:rest> catch-all below still
    # serves any stats sub-path on a cold load / refresh, including ones not named here.
    path("competitions/stats/<int:pk>/overview", core_views.frontend, name="competition_stats_overview"),
    path("competitions/stats/<int:pk>/overview/elograph", core_views.frontend, name="competition_stats_elograph"),
    path("competitions/stats/<int:pk>/overview/winsbytime", core_views.frontend, name="competition_stats_winsbytime"),
    path("competitions/stats/<int:pk>/overview/winsbyrace", core_views.frontend, name="competition_stats_winsbyrace"),
    path("competitions/stats/<int:pk>/results", core_views.frontend, name="competition_stats_results"),
    path("competitions/stats/<int:pk>/maps", core_views.frontend, name="competition_stats_maps"),
    path("competitions/stats/<int:pk>/matchups", core_views.frontend, name="competition_stats_matchups"),
    path("competitions/stats/<int:pk>/<path:rest>", core_views.frontend, name="bot_competition_stats"),
    path("botupload/", core_views.BotUpload.as_view(), name="botupload"),
    path("requestmatch/", core_views.RequestMatch.as_view(), name="requestmatch"),
    path("avatar/", include("avatar.urls")),
    path("swagger/", schema_view.with_ui("swagger", cache_timeout=0), name="schema-swagger-ui"),
    path("finance/", core_views.project_finance, name="finance"),
    path("profile/", core_views.UserProfile.as_view(), name="profile"),
    path("profile/edit/", core_views.UserProfileUpdate.as_view(), name="profile_edit"),
    path("profile/token/", core_views.UserTokenDetailView.as_view(), name="profile_token"),
    path("profile/unlink/discord/", core_views.UnlinkDiscordView.as_view(), name="unlink_discord"),
    path("profile/unlink/patreon/", core_views.UnlinkPatreonView.as_view(), name="unlink_patreon"),
    path("notifications/", include("django_nyt.urls")),
    path("wiki/", include("wiki.urls")),
    path("discord/", include("discord_bind.urls")),
    path("patreon/", include("aiarena.patreon.urls")),
    path("sitemap.xml/", sitemap, {"sitemaps": sitemaps}, name="django.contrib.sitemaps.views.sitemap"),
    path("robots.txt", include("robots.urls")),
    path("private-media/", include(private_storage.urls)),
    path("dashboard/", core_views.frontend, name="dashboard_root"),
    path("dashboard/bots/", core_views.frontend, name="dashboard_bots"),
    path("dashboard/match-requests/", core_views.frontend, name="dashboard_match_requests"),
    path("dashboard/profile/", core_views.frontend, name="dashboard_profile"),
    # Serves any other dashboard sub-path on a cold load (incl. React's own 404). Not
    # reversible to a specific path — the named entries above are the reverse targets.
    re_path("^dashboard/.*", core_views.frontend, name="dashboard"),
] + static(
    settings.MEDIA_URL, document_root=settings.MEDIA_ROOT
)  # https://stackoverflow.com/questions/5517950/django-media-url-and-media-root

handler403 = core_views.http_403.react_403
handler404 = core_views.http_404.react_404

if settings.DJDT:
    # debug_toolbar isn't in INSTALLED_APPS outside of DJDT (see aiarena/settings/__init__.py),
    # so importing its urls (which pulls in a real Model) must stay gated the same way.
    import debug_toolbar

    urlpatterns = [path("__debug__/", include(debug_toolbar.urls))] + urlpatterns

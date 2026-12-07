"""
URL configuration for bluetide project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.0/topics/http/urls/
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


from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from bluetideapp import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "entrar/",
        auth_views.LoginView.as_view(template_name="login.html", redirect_authenticated_user=True),
        name="login",
    ),
    path("sair/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.home, name="home"),
    path("pesquisa/", views.pesquisa, name="pesquisa"),
    path("web/", views.mapa_web, name="mapa_web"),
    path("perfil/", views.perfil, name="perfil"),
    path("favoritos/", views.favoritos, name="favoritos"),
    path("favoritos/<slug:slug>/", views.favoritar, name="favoritar"),
    path("faq/", views.duvidas, name="duvidas"),
    path("alertas/", views.alertas, name="alertas"),
    path("filtros/", views.filtros, name="filtros"),
    path("comparar/", views.comparar, name="comparar"),
    path("detalhes/", views.detalhes, name="detalhes"),
    path("praias/<slug:slug>/", views.detalhes, name="detalhes_praia"),
]

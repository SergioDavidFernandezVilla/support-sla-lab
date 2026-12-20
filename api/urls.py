from django.urls import path

from tickets import views

urlpatterns = [
    path("api/health", views.health),
    path("api/tickets", views.tickets),
    path("api/tickets/<int:pk>", views.ticket),
    path("api/tickets/<int:pk>/history", views.history),
]
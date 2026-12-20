from django.urls import path

from tickets import messaging, views

urlpatterns = [
    path("_gateway/tickets/<int:pk>/messages", messaging.messages),
    path("api/health", views.health),
    path("api/tickets", views.tickets),
    path("api/tickets/<int:pk>", views.ticket),
    path("api/tickets/<int:pk>/history", views.history),
]
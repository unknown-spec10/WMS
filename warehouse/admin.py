from django.contrib import admin

from .models import DailyOccupancySnapshot, Location, Pallet, Shuttle, StockMovement

admin.site.register(Location)
admin.site.register(Pallet)
admin.site.register(StockMovement)
admin.site.register(Shuttle)
admin.site.register(DailyOccupancySnapshot)

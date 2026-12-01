from datetime import timedelta

from django.utils import timezone


def sentinel_globals(request):
    """Small globals for every page: page-size options and the nav issue badge."""
    from .models import ServerEvent
    from .views import PAGE_SIZES
    try:
        errors = ServerEvent.objects.filter(
            level='ERROR', timestamp__gte=timezone.now() - timedelta(hours=24)
        ).count()
    except Exception:
        errors = 0
    return {'page_sizes': PAGE_SIZES, 'nav_errors_24h': errors}

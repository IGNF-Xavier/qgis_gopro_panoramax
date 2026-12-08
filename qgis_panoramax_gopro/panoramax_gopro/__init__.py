def classFactory(iface):
    from .plugin import PanoramaxGoproPlugin

    return PanoramaxGoproPlugin(iface)

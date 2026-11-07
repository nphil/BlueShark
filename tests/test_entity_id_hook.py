"""Entities opt in to in-place entity_id changes (Home Assistant 2026.11)."""

import importlib.util
import unittest

from custom_components.blueshark.entity_specs import RuntimeListenerMixin

HAVE_HA = importlib.util.find_spec("homeassistant") is not None


class EntityIdHookTests(unittest.TestCase):
    def test_mixin_implements_the_hook_next_to_async_added_to_hass(self):
        # Home Assistant 2026.11 keeps removing and re-adding an entity whose class defines
        # async_added_to_hass but not async_entity_id_changed (until 2027.11).
        self.assertIn("async_added_to_hass", vars(RuntimeListenerMixin))
        self.assertIn("async_entity_id_changed", vars(RuntimeListenerMixin))

    def test_hook_hands_over_to_the_base_class(self):
        calls = []

        class Base:
            def async_entity_id_changed(self, old_entity_id):
                calls.append(old_entity_id)

        class Entity(RuntimeListenerMixin, Base):
            pass

        Entity().async_entity_id_changed("sensor.old")
        self.assertEqual(calls, ["sensor.old"])


@unittest.skipUnless(HAVE_HA, "needs homeassistant")
class RealEntityClassesTests(unittest.TestCase):
    def test_platform_entities_are_covered_by_the_hook(self):
        from homeassistant.components.sensor import SensorEntity

        from custom_components.blueshark.sensor import _BlueSharkDeviceSensor

        # On 2026.10 Entity has no hook; the class still declares it through the mixin.
        self.assertTrue(issubclass(_BlueSharkDeviceSensor, SensorEntity))
        self.assertIn("async_entity_id_changed", dir(_BlueSharkDeviceSensor))

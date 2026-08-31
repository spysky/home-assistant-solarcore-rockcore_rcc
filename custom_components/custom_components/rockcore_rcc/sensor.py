from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfPower, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed

from .api import RccApiError, RccClient, RccStation
from .const import CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="current_power",
        translation_key="current_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="today_energy",
        translation_key="today_energy",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key="total_energy",
        translation_key="total_energy",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key="last_report_time",
        translation_key="last_report_time",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = RockcoreRccCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN][entry.entry_id]["coordinator"] = coordinator

    entities: list[RockcoreRccSensor] = []
    for station_id in coordinator.data:
        for description in SENSOR_DESCRIPTIONS:
            entities.append(RockcoreRccSensor(coordinator, station_id, description))
    async_add_entities(entities)


class RockcoreRccCoordinator(DataUpdateCoordinator[dict[int, dict]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.client = RccClient(
            async_get_clientsession(hass),
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
        )
        interval = entry.data.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
        )

    async def _async_update_data(self) -> dict[int, dict]:
        try:
            stations = await self.client.query_user_station_list()
        except RccApiError as err:
            # Token may have expired or been invalidated; retry once with fresh login.
            try:
                await self.client.login()
                stations = await self.client.query_user_station_list()
            except RccApiError as retry_err:
                raise UpdateFailed(str(retry_err)) from retry_err
            except Exception as retry_err:
                raise UpdateFailed(str(retry_err)) from retry_err
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        return {station.station_id: self._station_to_data(station) for station in stations}

    @staticmethod
    def _station_to_data(station: RccStation) -> dict:
        data = asdict(station)
        # Home Assistant timestamp sensors must expose an ISO-8601 timestamp or None.
        # The RCC API documentation only says this is a string, so keep it as an attribute
        # and expose it as a normal string if Home Assistant rejects the value.
        return data


class RockcoreRccSensor(CoordinatorEntity[RockcoreRccCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RockcoreRccCoordinator,
        station_id: int,
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.station_id = station_id
        self.entity_description = description
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{description.key}"

    @property
    def native_value(self):
        value = self.coordinator.data.get(self.station_id, {}).get(self.entity_description.key)
        if self.entity_description.key == "last_report_time":
            # If Home Assistant cannot parse the string, the entity will be unavailable;
            # the raw value is still available in attributes for troubleshooting.
            return value
        return value

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data.get(self.station_id, {})
        return {
            "station_id": self.station_id,
            "station_name": data.get("name"),
            "raw_last_report_time": data.get("last_report_time"),
            "current_power_unit_from_api": data.get("current_power_unit"),
            "total_energy_unit_from_api": data.get("total_energy_unit"),
            "today_energy_unit_from_api": data.get("today_energy_unit"),
        }

    @property
    def device_info(self):
        data = self.coordinator.data.get(self.station_id, {})
        return {
            "identifiers": {(DOMAIN, str(self.station_id))},
            "name": data.get("name") or f"Rockcore RC-C {self.station_id}",
            "manufacturer": "Rockcore / RCC",
            "model": "RC-C Solar Station",
        }

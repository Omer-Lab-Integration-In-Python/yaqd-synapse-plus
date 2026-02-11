__all__ = ["SynapsePlus"]

import asyncio
from typing import Dict, Any, List

from yaqd_core import IsDaemon, HasMeasureTrigger, IsSensor
from horiba_sdk.devices.device_manager import DeviceManager
from horiba_sdk.devices.single_devices.ccd import ChargeCoupledDevice


class SynapsePlus(HasMeasureTrigger, IsSensor, IsDaemon):
    _kind = "synapse-plus"

    def __init__(self, name, config, config_filepath):
        super().__init__(name, config, config_filepath)
        
        # Store config for later async initialization
        self._icl_ip = self._config["icl_ip"]
        self._icl_port = self._config["icl_port"]
        self._device_index = self._config.get("device_index", 0)
        self._initial_exposure = self._config.get("exposure_time", 100)
        
        # Initialize device references
        self._device_manager = None
        self._ccd = None
        self._initialized = False
        
        # Define sensor channels
        self._channel_names = ["spectrum"]
        self._channel_shapes = {"spectrum": []}  # Will be updated when we get actual data
        
    async def _initialize_device(self):
        """Async initialization of the CCD device."""
        if self._initialized:
            return
            
        # Initialize the Horiba SDK
        self._device_manager = DeviceManager(
            start_icl=True,
            icl_ip=self._icl_ip,
            icl_port=self._icl_port,
            enable_binary_messages=True,
            enable_logging=False
        )
        
        # Start the device manager and discover devices
        await self._device_manager.start()
        await self._device_manager.discover_devices()
        
        # Get the CCD device
        ccds = self._device_manager.charge_coupled_devices
        if not ccds:
            raise RuntimeError("No CCD devices found")
        
        if self._device_index >= len(ccds):
            raise RuntimeError(f"Device index {self._device_index} out of range. Found {len(ccds)} CCDs")
        
        self._ccd: ChargeCoupledDevice = ccds[self._device_index]
        
        # Open the camera
        await self._ccd.open()
        self.logger.info(f"Opened CCD device: {self._ccd.id}")
        
        # Set initial exposure time from config
        await self._ccd.set_exposure_time(self._initial_exposure)
        self._state["exposure_time"] = self._initial_exposure
        self.logger.info(f"Set initial exposure time to {self._initial_exposure} ms")
        
        self._initialized = True

    async def close(self):
        """Close the CCD device and clean up."""
        if self._ccd is not None and self._ccd.is_open:
            await self._ccd.close()
            self.logger.info("Closed CCD device")
        if self._device_manager is not None:
            await self._device_manager.stop()
            self.logger.info("Stopped device manager")

    async def update_state(self):
        """Continually monitor and update the current daemon state."""
        # Initialize device on first run
        await self._initialize_device()
        
        while True:
            await asyncio.sleep(0.1)

    async def _measure(self):
        """Perform a single measurement acquisition."""
        # Ensure device is initialized
        if not self._initialized:
            await self._initialize_device()
        
        # Start acquisition
        await self._ccd.acquisition_start(open_shutter=True)
        
        # Wait for acquisition to complete
        while not await self._ccd.get_acquisition_ready():
            await asyncio.sleep(0.01)
        
        # Get the data
        data = await self._ccd.get_acquisition_data()
        
        # Extract the spectrum data from the returned dictionary
        # The exact structure depends on the horiba_sdk implementation
        # Typically it returns something like {"data": [...], "x_axis": [...]}
        if "data" in data:
            spectrum = data["data"]
        else:
            # If the structure is different, adjust accordingly
            spectrum = list(data.values())[0] if data else []
        
        # Update measured values
        self._measured["spectrum"] = spectrum
        
        return self._measured

    async def _set_exposure_time_async(self, time_ms: int):
        """Async implementation of setting exposure time."""
        # Ensure device is initialized
        if not self._initialized:
            await self._initialize_device()
            
        await self._ccd.set_exposure_time(time_ms)
        self._state["exposure_time"] = time_ms
        self.logger.info(f"Set exposure time to {time_ms} ms")

    def set_exposure_time(self, time_ms: int):
        """Set the exposure time for acquisitions."""
        # Schedule the async operation in the running event loop
        asyncio.create_task(self._set_exposure_time_async(time_ms))

    def get_exposure_time(self) -> int:
        """Get the current exposure time."""
        return self._state["exposure_time"]

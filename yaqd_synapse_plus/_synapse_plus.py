__all__ = ["SynapsePlus"]

import asyncio
from typing import Dict, Any, List
import numpy as np

from yaqd_core import IsDaemon, HasMeasureTrigger, IsSensor
from horiba_sdk.devices.device_manager import DeviceManager
from horiba_sdk.devices.single_devices.ccd import ChargeCoupledDevice
from horiba_sdk.core.acquisition_format import AcquisitionFormat
from horiba_sdk.core.x_axis_conversion_type import XAxisConversionType
from horiba_sdk.core.timer_resolution import TimerResolution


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
        
        # Get CCD configuration
        ccd_config = await self._ccd.get_configuration()
        chip_x = int(ccd_config['chipWidth'])
        chip_y = int(ccd_config['chipHeight'])
        
        # Core config functions
        await self._ccd.set_acquisition_format(1, AcquisitionFormat.SPECTRA_IMAGE)
        await self._ccd.set_region_of_interest(
            1, 0, 0, chip_x, chip_y, 1, 1
        )  # Set default ROI, if you want a custom ROI, pass the parameters
        
        # Will acquire in pixel domain
        await self._ccd.set_x_axis_conversion_type(XAxisConversionType.NONE)
        
        await self._ccd.set_acquisition_count(1)
        
        # Set timer resolution and exposure time
        exposure_time = self._state["exposure_time"]  # in ms
        await self._ccd.set_timer_resolution(TimerResolution.MILLISECONDS)
        await self._ccd.set_exposure_time(exposure_time)
        
        # Wait for CCD to be ready
        max_wait = 10  # seconds
        wait_count = 0
        while not await self._ccd.get_acquisition_ready():
            await asyncio.sleep(0.1)
            wait_count += 1
            if wait_count > max_wait * 10:
                raise TimeoutError("CCD did not become ready for acquisition")
        
        self.logger.info('Starting acquisition...')
        await self._ccd.acquisition_start(open_shutter=True)
        raw_data = []
        while True:
            try:
                await asyncio.sleep((exposure_time/1000)*2)
                raw_data = await self._ccd.get_acquisition_data()
                break
            except Exception as e:
                self.logger.error(f"Error: {e}")
                self.logger.info("Data not ready yet...")
        
        self.logger.info(f'Acquired data: {raw_data}')
        
        # Extract the spectrum data from the returned dictionary
        spectrum = []
        x_data = []
        
        if isinstance(raw_data, dict) and "acquisition" in raw_data:
            try:
                # Handle the Horiba SDK structure for image data
                x_data = raw_data['acquisition'][0]['roi'][0]['xData'][0]
                y_data = raw_data['acquisition'][0]['roi'][0]['yData']
                
                # Convert y_data to 1D spectrum if it's 2D
                if isinstance(y_data, list) and len(y_data) > 0:
                    if isinstance(y_data[0], list):
                        # 2D data - sum along vertical axis to get 1D spectrum
                        y_array = np.array(y_data)
                        spectrum = np.sum(y_array, axis=0).tolist()
                        self.logger.info(f"Converted 2D image to 1D spectrum, shape: {y_array.shape} -> {len(spectrum)}")
                    else:
                        # Already 1D
                        spectrum = y_data
                        self.logger.info(f"1D spectrum, length: {len(spectrum)}")
                else:
                    spectrum = y_data if isinstance(y_data, list) else []
                
                self.logger.info(f"X-axis data points: {len(x_data)}, Spectrum points: {len(spectrum)}")
                
            except (KeyError, IndexError, TypeError) as e:
                self.logger.error(f"Error extracting data from acquisition structure: {e}")
                # Fallback to simple extraction
                spectrum = []
        
        # Fallback for other data structures
        if not spectrum and isinstance(raw_data, dict):
            if "data" in raw_data:
                data_array = raw_data["data"]
                if isinstance(data_array, list):
                    data_array = np.array(data_array)
                if isinstance(data_array, np.ndarray) and data_array.ndim == 2:
                    spectrum = np.sum(data_array, axis=0).tolist()
                elif isinstance(data_array, np.ndarray):
                    spectrum = data_array.tolist()
                else:
                    spectrum = list(data_array) if hasattr(data_array, '__iter__') else []
        elif not spectrum and isinstance(raw_data, np.ndarray):
            if raw_data.ndim == 2:
                spectrum = np.sum(raw_data, axis=0).tolist()
            else:
                spectrum = raw_data.tolist()
        elif not spectrum and isinstance(raw_data, list):
            spectrum = raw_data
        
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

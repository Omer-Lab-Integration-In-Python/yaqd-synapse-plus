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
        
        # Initialize error state
        self._state["last_error"] = None
        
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
        try:
            # Clear any previous error
            self._state["last_error"] = None
            
            # Ensure device is initialized
            if not self._initialized:
                await self._initialize_device()
            
            # Check if camera is actually responsive before attempting measurement
            if not await self.verify_camera_responsive():
                raise RuntimeError("Cannot measure: camera is not responding (may be powered off or disconnected)")
            
            # Get CCD configuration
            ccd_config = await self._ccd.get_configuration()
            chip_x = int(ccd_config['chipWidth'])
            chip_y = int(ccd_config['chipHeight'])
            
            # Log available speeds and gains for optimization
            self.logger.info(f"CCD config keys: {list(ccd_config.keys())}")
            if 'speeds' in ccd_config:
                self.logger.info(f"Available speeds: {ccd_config['speeds']}")
            if 'gains' in ccd_config:
                self.logger.info(f"Available gains: {ccd_config['gains']}")
            
            # Set fastest readout speed to minimize readout time
            # Higher speed token typically means faster readout (but may have more noise)
            try:
                await self._ccd.set_speed(2)
                current_speed = await self._ccd.get_speed_token()
                self.logger.info(f"Current speed token: {current_speed}")
                
                
                # Try to set to fastest speed (typically highest token number)
                if 'speeds' in ccd_config and ccd_config['speeds']:
                    # Get the highest speed token available
                    max_speed = max(ccd_config['speeds'].keys()) if isinstance(ccd_config['speeds'], dict) else max(ccd_config['speeds'])
                    await self._ccd.set_speed(max_speed)
                    self.logger.info(f"Set speed to maximum: {max_speed}")
            except Exception as e:
                self.logger.warning(f"Could not set speed: {e}")
            
            # Set gain for faster readout if available
            try:
                current_gain = await self._ccd.get_gain_token()
                self.logger.info(f"Current gain token: {current_gain}")
                
                # Higher gain can allow faster readout
                if 'gains' in ccd_config and ccd_config['gains']:
                    max_gain = max(ccd_config['gains'].keys()) if isinstance(ccd_config['gains'], dict) else max(ccd_config['gains'])
                    await self._ccd.set_gain(max_gain)
                    self.logger.info(f"Set gain to maximum: {max_gain}")
            except Exception as e:
                self.logger.warning(f"Could not set gain: {e}")
            
            # Core config functions
            await self._ccd.set_acquisition_format(1, AcquisitionFormat.SPECTRA_IMAGE)
            
            # Set region of interest with configurable binning
            # Higher y_binning reduces readout time significantly
            y_binning = self._config.get("y_binning", 1)
            roi_height = self._config.get("roi_height", 0)
            #y_binning = 256
            # Use configured ROI height or full chip
            actual_height = roi_height if roi_height > 0 else chip_y
            
            await self._ccd.set_region_of_interest(
                1, 0, 0, chip_x, actual_height, 1, y_binning
            )
            self.logger.info(f"ROI set to: x={chip_x}, y={actual_height}, x_bin=1, y_bin={y_binning}")
            if y_binning > 1:
                self.logger.info(f"Using {y_binning}x vertical binning for faster readout")
            if roi_height > 0 and roi_height < chip_y:
                self.logger.info(f"Using reduced ROI height ({roi_height} vs {chip_y}) for faster readout")
            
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
                    await asyncio.sleep(0.1)
                    raw_data = await self._ccd.get_acquisition_data()
                    break
                except Exception as e:
                    pass
                    #self.logger.error(f"Error: {e}")
                    #self.logger.info("Data not ready yet...")
            
            #self.logger.info(f'Acquired data: {raw_data}')
            
            # Extract the spectrum data from the returned dictionary
            spectrum = []
            x_data = []
            
            if isinstance(raw_data, dict) and "acquisition" in raw_data:
                try:
                    # Handle the Horiba SDK structure for image data
                    # Note: xData[0] might be a single element, not the full array
                    x_data_full = raw_data['acquisition'][0]['roi'][0]['xData']
                    y_data = raw_data['acquisition'][0]['roi'][0]['yData']
                    
                    # xData[0] is typically the x-axis values for the first ROI
                    if isinstance(x_data_full, list) and len(x_data_full) > 0:
                        x_data = x_data_full[0]
                    else:
                        x_data = x_data_full
                    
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
                    
                    # Only log x_data length if it's a list/array
                    if isinstance(x_data, (list, np.ndarray)):
                        self.logger.info(f"X-axis data points: {len(x_data)}, Spectrum points: {len(spectrum)}")
                    else:
                        self.logger.info(f"X-axis data type: {type(x_data)}, Spectrum points: {len(spectrum)}")
                    
                except (KeyError, IndexError, TypeError, ValueError) as e:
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
            # Ensure spectrum is a plain Python list with native types
            if spectrum:
                # Convert numpy types to native Python types and check for invalid values
                converted_spectrum = []
                for x in spectrum:
                    if isinstance(x, (np.integer, np.floating)):
                        val = float(x)
                        # Check for NaN or inf which can cause serialization issues
                        if np.isnan(val) or np.isinf(val):
                            self.logger.warning(f"Found invalid value in spectrum: {val}, replacing with 0")
                            val = 0.0
                        converted_spectrum.append(val)
                    else:
                        converted_spectrum.append(x)
                spectrum = converted_spectrum
                self.logger.info(f"Spectrum data type check - first element type: {type(spectrum[0])}, value: {spectrum[0]}")
            
            self._measured["spectrum"] = spectrum
            
            # Update channel shape to match the actual data
            if spectrum and isinstance(spectrum, list):
                self._channel_shapes["spectrum"] = [len(spectrum)]
                self.logger.info(f"Updated channel shape: {self._channel_shapes['spectrum']}, spectrum length: {len(spectrum)}")
                
                # Convert to ndarray format for yaq
                spectrum_array = np.array(spectrum, dtype=np.float64)
                self._measured["spectrum"] = {
                    "shape": list(spectrum_array.shape),
                    "typestr": spectrum_array.dtype.str,
                    "data": spectrum_array.tobytes(),
                    "version": 1
                }
                self.logger.info(f"Converted spectrum to ndarray format: shape={spectrum_array.shape}, dtype={spectrum_array.dtype}")
            else:
                self._channel_shapes["spectrum"] = []
                self.logger.warning(f"Spectrum is empty or invalid type: {type(spectrum)}")
            
            self.logger.info(f"Measurement complete with {len(spectrum)} spectrum points")
            
            # Manually clear busy flag to allow next measurement
            self._busy = False
            
            # Log what we're returning for debugging
            self.logger.info(f"Returning _measured keys: {list(self._measured.keys())}")
            if isinstance(self._measured['spectrum'], dict):
                self.logger.info(f"Spectrum as ndarray format with shape: {self._measured['spectrum']['shape']}")
            
            return self._measured
            
        except Exception as e:
            self.logger.error(f"Exception in _measure(): {e}", exc_info=True)
            # Store error in state so clients can check it
            self._state["last_error"] = str(e)
            # Clear busy flag even on error
            self._busy = False
            # Re-raise the exception so the client gets an error response
            raise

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

    def is_camera_open(self) -> bool:
        """Check if the camera is currently open and operational."""
        return self._ccd is not None and self._ccd.is_open
    
    async def verify_camera_responsive(self) -> bool:
        """Verify that the camera is actually responsive by attempting communication."""
        if self._ccd is None or not self._ccd.is_open:
            return False
        
        try:
            # Try to get camera configuration to verify it's actually responsive
            await asyncio.wait_for(self._ccd.get_configuration(), timeout=2.0)
            return True
        except (asyncio.TimeoutError, Exception) as e:
            self.logger.warning(f"Camera not responsive: {e}")
            return False
    
    def get_last_error(self) -> str:
        """Get the last error message from a failed measurement, or None if no error."""
        return self._state.get("last_error")
    
    def clear_last_error(self):
        """Clear the last error message."""
        self._state["last_error"] = None
    
    def get_detected_cameras(self) -> List[Dict[str, Any]]:
        """Get information about all detected CCD cameras.
        Note: This returns cameras detected at initialization. 
        To detect newly connected cameras, restart the daemon."""
        if self._device_manager is None:
            return []
        
        try:
            # Get currently known CCD devices (discovered during init)
            # Don't re-discover to avoid interfering with the event loop
            ccds = self._device_manager.charge_coupled_devices
            
            camera_info = []
            for idx, ccd in enumerate(ccds):
                info = {
                    "index": idx,
                    "is_open": bool(ccd.is_open) if hasattr(ccd, 'is_open') else False,
                    "count": len(ccds)
                }
                camera_info.append(info)
            
            return camera_info
        except Exception as e:
            self.logger.error(f"Error getting detected cameras: {e}", exc_info=True)
            return []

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
    """yaq daemon for controlling Horiba Synapse Plus CCD cameras.

    This daemon provides a standardized interface for spectroscopy measurements
    using Horiba Synapse Plus CCD cameras through the Horiba SDK. It implements
    the yaq protocol with sensor, measurement trigger, and daemon traits.

    The daemon handles:
    - Async device initialization and discovery
    - Configurable exposure times, ROI, and binning
    - Automatic speed/gain optimization for fast readout
    - 2D image to 1D spectrum conversion (vertical binning)
    - Error handling and camera responsiveness verification

    Configuration Parameters:
        icl_ip (str): IP address of the Horiba ICL server (default: "127.0.0.1")
        icl_port (str): Port of the ICL server (default: "25010")
        device_index (int): Index of the CCD if multiple connected (default: 0)
        exposure_time (int): Initial exposure time in milliseconds (default: 100)
        y_binning (int): Vertical binning factor - 1, 2, or 4 (default: 1)
        roi_height (int): ROI height in pixels, 0 for full chip (default: 0)

    State Variables:
        exposure_time (int): Current exposure time in milliseconds
        last_error (str|None): Last error message from failed measurement
        camera_connected (bool|None): Current connection status (None=unknown, True=connected, False=disconnected)
        last_connection_check (float|None): Timestamp of last connection health check
        connection_error_count (int): Number of consecutive failed connection attempts

    Channels:
        spectrum: 1D numpy array of spectral intensity values

    Example:
        >>> # Create daemon from config file
        >>> daemon = SynapsePlus("synapse", config, "config.toml")
        >>>
        >>> # Set exposure time
        >>> daemon.set_exposure_time(500)  # 500 ms
        >>>
        >>> # Trigger measurement
        >>> await daemon.measure()
        >>>
        >>> # Get measured spectrum
        >>> spectrum_data = daemon.get_measured()["spectrum"]

    Notes:
        - Device initialization is lazy (occurs on first measurement)
        - 2D images are automatically summed along vertical axis to 1D spectrum
        - Speed and gain are auto-optimized for fastest readout
        - Camera responsiveness is verified before each measurement
    """
    _kind = "synapse-plus"

    def __init__(self, name, config, config_filepath):
        """Initialize the SynapsePlus daemon.

        Args:
            name (str): Unique name for this daemon instance
            config (dict): Configuration dictionary containing:
                - icl_ip (str): Horiba ICL server IP address
                - icl_port (str): Horiba ICL server port
                - device_index (int, optional): CCD device index if multiple connected
                - exposure_time (int, optional): Initial exposure time in milliseconds
                - y_binning (int, optional): Vertical binning factor (1, 2, or 4)
                - roi_height (int, optional): ROI height in pixels (0 = full chip)
            config_filepath (str): Path to the configuration file

        Notes:
            Device initialization is deferred until first measurement to allow
            daemon startup even when camera is not connected.
        """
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
        
        # Initialize connection monitoring state
        self._state["camera_connected"] = None
        self._state["last_connection_check"] = None
        self._state["connection_error_count"] = 0
        
    async def _initialize_device(self):
        """Async initialization of the CCD device.

        This method performs the following steps:
        1. Starts the Horiba DeviceManager with ICL server connection
        2. Discovers all connected CCD devices
        3. Opens the specified CCD device by index
        4. Sets the initial exposure time from configuration

        Raises:
            RuntimeError: If no CCD devices are found or device_index is out of range

        Notes:
            - This method is idempotent (safe to call multiple times)
            - Initialization is deferred until first measurement call
            - Uses lazy initialization to allow daemon startup without connected camera
        """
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
        
        # Wait for camera to fully initialize after opening
        await asyncio.sleep(1.0)
        self.logger.info("Waited 1 second for camera to settle after opening")
        
        # Set initial exposure time from config
        await self._ccd.set_exposure_time(self._initial_exposure)
        self._state["exposure_time"] = self._initial_exposure
        self.logger.info(f"Set initial exposure time to {self._initial_exposure} ms")
        
        self._initialized = True
        # Mark camera as connected immediately after successful initialization
        self._state["camera_connected"] = True
        self._state["connection_error_count"] = 0
        self.logger.info("Camera initialized and marked as connected")

    async def close(self):
        """Close the CCD device and clean up resources.

        Performs proper shutdown of:
        - CCD camera connection
        - Horiba DeviceManager

        This method is automatically called during daemon shutdown.
        """
        if self._ccd is not None and self._ccd.is_open:
            await self._ccd.close()
            self.logger.info("Closed CCD device")
        if self._device_manager is not None:
            await self._device_manager.stop()
            self.logger.info("Stopped device manager")

    async def update_state(self):
        """Continually monitor and update the current daemon state.

        This background task runs continuously during daemon lifetime and:
        - Triggers device initialization on first run
        - Polls camera responsiveness every 1 second
        - Re-discovers devices every 5 seconds to detect hot-plugged cameras
        - Maintains daemon state at 10 Hz update rate

        The method runs in an infinite loop and is managed by the yaq framework.
        """
        # Initialize device on first run
        try:
            await self._initialize_device()
            self.logger.info(f"Initial device initialization succeeded, initialized={self._initialized}")
        except Exception as e:
            self.logger.warning(f"Initial device initialization failed: {e}. Will retry during rediscovery.")

        # Delay first health check to allow camera to fully stabilize
        last_health_check = asyncio.get_event_loop().time() - 0.5  # Check in 0.5 seconds
        last_rediscovery = 0
        health_check_interval = 1.0  # Check existing camera every 1 second
        rediscovery_interval = 5.0   # Rediscover devices every 5 seconds
        
        while True:
            current_time = asyncio.get_event_loop().time()
            
            # HEALTH CHECK: Verify existing camera is still responsive
            if current_time - last_health_check >= health_check_interval:
                if self._initialized and self._ccd is not None:
                    self.logger.debug(f"Health check: initialized={self._initialized}, ccd={self._ccd is not None}, is_open={self._ccd.is_open if self._ccd else None}")
                    is_connected = await self.verify_camera_responsive()
                    self.logger.debug(f"Health check result: is_connected={is_connected}")
                    
                    # Detect status change
                    previous_status = self._state.get("camera_connected")
                    if previous_status != is_connected:
                        if is_connected:
                            self.logger.info("Camera reconnected/responsive")
                            self._state["connection_error_count"] = 0
                        else:
                            self.logger.warning("Camera disconnected/unresponsive")
                    
                    self._state["camera_connected"] = is_connected
                    self._state["last_connection_check"] = current_time
                    
                    if not is_connected:
                        self._state["connection_error_count"] = self._state.get("connection_error_count", 0) + 1
                    else:
                        self._state["connection_error_count"] = 0
                else:
                    # Device not initialized yet
                    self.logger.debug(f"Health check skipped: initialized={self._initialized}, ccd={self._ccd is not None}")
                    self._state["camera_connected"] = False
                    self._state["last_connection_check"] = current_time
                    self._state["connection_error_count"] = self._state.get("connection_error_count", 0) + 1
                
                last_health_check = current_time
            
            # DEVICE REDISCOVERY: Check for new/reconnected cameras
            if current_time - last_rediscovery >= rediscovery_interval:
                await self._rediscover_cameras()
                last_rediscovery = current_time
            
            await asyncio.sleep(0.1)

    async def _rediscover_cameras(self):
        """Periodically rediscover devices to detect hot-plugged cameras.
        
        This method:
        1. Re-runs device discovery on the existing DeviceManager
        2. Checks if our configured device_index is now available
        3. Automatically reconnects if camera was previously unavailable
        4. Updates connection status accordingly
        
        Notes:
            - Safe to call while camera is already connected
            - Won't disrupt active measurements
            - Allows detection of newly plugged cameras
        """
        if self._device_manager is None:
            # Try to initialize device manager if it doesn't exist yet
            try:
                self._device_manager = DeviceManager(
                    start_icl=True,
                    icl_ip=self._icl_ip,
                    icl_port=self._icl_port,
                    enable_binary_messages=True,
                    enable_logging=False
                )
                await self._device_manager.start()
                self.logger.info("Device manager initialized during rediscovery")
            except Exception as e:
                self.logger.debug(f"Could not initialize device manager: {e}")
                return
        
        try:
            # Rediscover without logging (to avoid spam)
            await self._device_manager.discover_devices()
            
            ccds = self._device_manager.charge_coupled_devices
            
            # Check if we should reconnect
            needs_reconnect = False
            reconnect_reason = ""
            
            if not self._initialized:
                # Never initialized - try to connect
                needs_reconnect = len(ccds) > self._device_index
                reconnect_reason = "initial connection"
            elif self._ccd is None or not self._ccd.is_open:
                # Was connected but lost connection - try to reconnect
                needs_reconnect = len(ccds) > self._device_index
                reconnect_reason = "reconnection after disconnection"
            
            # Attempt reconnection if needed
            if needs_reconnect:
                self._ccd = ccds[self._device_index]
                await self._ccd.open()
                self.logger.info(f"Successfully opened CCD device ({reconnect_reason}): {self._ccd.id}")
                
                # Restore exposure time from state
                exposure_time = self._state.get("exposure_time", self._initial_exposure)
                await self._ccd.set_exposure_time(exposure_time)
                
                self._initialized = True
                self._state["camera_connected"] = True
                self._state["connection_error_count"] = 0
                self.logger.info(f"Camera reconfigured with exposure time {exposure_time} ms")
            
        except Exception as e:
            self.logger.debug(f"Rediscovery check: {e}")
            # Don't spam logs - this is expected when camera is unplugged

    async def _measure(self):
        """Perform a single spectroscopy measurement acquisition.

        This is the core measurement method that orchestrates the complete
        acquisition pipeline:

        1. **Initialization & Validation**
           - Ensures device is initialized
           - Verifies camera responsiveness

        2. **Configuration Retrieval**
           - Gets CCD chip dimensions and capabilities
           - Logs available speed/gain options

        3. **Performance Optimization**
           - Sets maximum readout speed (trades noise for speed)
           - Configures highest gain setting

        4. **Acquisition Setup**
           - Configures acquisition format (SPECTRA_IMAGE)
           - Sets Region of Interest (ROI) with vertical binning
           - Configures X-axis as pixel domain (no wavelength conversion)
           - Sets exposure time and timer resolution

        5. **Data Acquisition**
           - Waits for camera ready state (10s timeout)
           - Starts acquisition with shutter open
           - Polls for acquisition data

        6. **Data Processing**
           - Extracts spectrum from nested SDK response structure
           - Converts 2D images to 1D spectrum (vertical sum)
           - Validates data (checks for NaN/Inf values)
           - Converts to yaq ndarray format

        Returns:
            dict: Measured data with "spectrum" key containing ndarray format:
                {
                    "shape": [int],      # Length of spectrum
                    "typestr": str,      # NumPy dtype string
                    "data": bytes,       # Binary spectrum data
                    "version": 1         # Format version
                }

        Raises:
            RuntimeError: If camera is not responsive or not initialized
            TimeoutError: If camera doesn't become ready within timeout
            Exception: Any error during acquisition (stored in state["last_error"])

        Notes:
            - Automatically clears busy flag on completion or error
            - Errors are logged and stored in state for client inspection
            - ROI and binning can significantly reduce acquisition time
            - 2D images are summed along vertical axis to produce 1D spectrum
        """
        try:
            # Clear any previous error
            self._state["last_error"] = None
            
            # Ensure device is initialized
            if not self._initialized:
                await self._initialize_device()
            
            # Check if camera is actually responsive before attempting measurement
            if not await self.verify_camera_responsive():
                raise RuntimeError("Cannot measure: camera is not responding (may be powered off or disconnected)")
            
            # STEP 1: Get CCD configuration to determine chip dimensions and capabilities
            ccd_config = await self._ccd.get_configuration()
            chip_x = int(ccd_config['chipWidth'])
            chip_y = int(ccd_config['chipHeight'])

            # Log available speeds and gains for optimization
            self.logger.info(f"CCD config keys: {list(ccd_config.keys())}")
            if 'speeds' in ccd_config:
                self.logger.info(f"Available speeds: {ccd_config['speeds']}")
            if 'gains' in ccd_config:
                self.logger.info(f"Available gains: {ccd_config['gains']}")
            
            # STEP 2: Optimize readout speed for fastest acquisition
            # Higher speed token = faster readout but potentially more noise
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
            
            # STEP 3: Configure acquisition parameters
            # Set format to SPECTRA_IMAGE to get spectroscopy data
            await self._ccd.set_acquisition_format(1, AcquisitionFormat.SPECTRA_IMAGE)

            # Set region of interest with configurable binning
            # Higher y_binning reduces readout time significantly by combining rows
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
            
            # Configure X-axis as pixel domain (no wavelength conversion)
            await self._ccd.set_x_axis_conversion_type(XAxisConversionType.NONE)

            # Single acquisition per trigger
            await self._ccd.set_acquisition_count(1)

            # Set timer resolution and exposure time from state
            exposure_time = self._state["exposure_time"]  # in ms
            await self._ccd.set_timer_resolution(TimerResolution.MILLISECONDS)
            await self._ccd.set_exposure_time(exposure_time)
            
            # STEP 4: Wait for camera to be ready for acquisition
            max_wait = 10  # seconds
            wait_count = 0
            while not await self._ccd.get_acquisition_ready():
                await asyncio.sleep(0.1)
                wait_count += 1
                if wait_count > max_wait * 10:
                    raise TimeoutError("CCD did not become ready for acquisition")

            # STEP 5: Start acquisition with shutter open
            self.logger.info('Starting acquisition...')
            await self._ccd.acquisition_start(open_shutter=True)

            # Poll for acquisition data (blocks until exposure + readout complete)
            raw_data = []
            while True:
                try:
                    await asyncio.sleep(0.1)
                    raw_data = await self._ccd.get_acquisition_data()
                    break
                except Exception as e:
                    # Data not ready yet, continue polling
                    pass

            # STEP 6: Extract spectrum data from nested SDK response structure
            # The Horiba SDK returns data in a complex nested dictionary format
            spectrum = []
            x_data = []
            
            if isinstance(raw_data, dict) and "acquisition" in raw_data:
                try:
                    # PRIMARY PARSING PATH: Standard Horiba SDK structure
                    # Structure: {'acquisition': [{'roi': [{'xData': [...], 'yData': [...]}]}]}
                    # xData contains pixel indices, yData contains intensity values
                    x_data_full = raw_data['acquisition'][0]['roi'][0]['xData']
                    y_data = raw_data['acquisition'][0]['roi'][0]['yData']
                    
                    # Extract x-axis data (pixel indices)
                    # xData[0] contains the x-axis values for the first ROI
                    if isinstance(x_data_full, list) and len(x_data_full) > 0:
                        x_data = x_data_full[0]
                    else:
                        x_data = x_data_full

                    # Convert yData to 1D spectrum (handle both 1D and 2D formats)
                    if isinstance(y_data, list) and len(y_data) > 0:
                        if isinstance(y_data[0], list):
                            # 2D image data - sum along vertical axis (rows) to get 1D spectrum
                            # This effectively bins all vertical pixels into a single spectrum
                            y_array = np.array(y_data)
                            spectrum = np.sum(y_array, axis=0).tolist()
                            self.logger.info(f"Converted 2D image to 1D spectrum, shape: {y_array.shape} -> {len(spectrum)}")
                        else:
                            # Already 1D spectrum (pre-binned by camera or single row)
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
                    # Primary path failed, will try fallback methods
                    spectrum = []

            # FALLBACK PATH 1: Alternative dictionary structure with "data" key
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

            # FALLBACK PATH 2: Direct numpy array response
            elif not spectrum and isinstance(raw_data, np.ndarray):
                if raw_data.ndim == 2:
                    spectrum = np.sum(raw_data, axis=0).tolist()  # Sum 2D -> 1D
                else:
                    spectrum = raw_data.tolist()  # Already 1D

            # FALLBACK PATH 3: Direct list response
            elif not spectrum and isinstance(raw_data, list):
                spectrum = raw_data

            # STEP 7: Validate and sanitize spectrum data
            # Ensure spectrum contains only valid, serializable Python types
            if spectrum:
                # Convert numpy types to native Python types and validate values
                converted_spectrum = []
                for x in spectrum:
                    if isinstance(x, (np.integer, np.floating)):
                        val = float(x)
                        # Check for NaN or inf which cause JSON serialization failures
                        if np.isnan(val) or np.isinf(val):
                            self.logger.warning(f"Found invalid value in spectrum: {val}, replacing with 0")
                            val = 0.0
                        converted_spectrum.append(val)
                    else:
                        converted_spectrum.append(x)
                spectrum = converted_spectrum
                self.logger.info(f"Spectrum data type check - first element type: {type(spectrum[0])}, value: {spectrum[0]}")

            self._measured["spectrum"] = spectrum

            # STEP 8: Convert to yaq ndarray format for efficient binary transport
            if spectrum and isinstance(spectrum, list):
                self._channel_shapes["spectrum"] = [len(spectrum)]
                self.logger.info(f"Updated channel shape: {self._channel_shapes['spectrum']}, spectrum length: {len(spectrum)}")

                # Create ndarray in yaq binary format (more efficient than JSON for large arrays)
                spectrum_array = np.array(spectrum, dtype=np.float64)
                self._measured["spectrum"] = {
                    "shape": list(spectrum_array.shape),      # [n] for 1D array
                    "typestr": spectrum_array.dtype.str,      # NumPy dtype string (e.g., '<f8')
                    "data": spectrum_array.tobytes(),         # Binary representation
                    "version": 1                              # Format version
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
        """Async implementation of setting exposure time.

        Args:
            time_ms (int): Exposure time in milliseconds

        Notes:
            This method ensures device initialization before setting exposure time.
        """
        # Ensure device is initialized
        if not self._initialized:
            await self._initialize_device()
            
        await self._ccd.set_exposure_time(time_ms)
        self._state["exposure_time"] = time_ms
        self.logger.info(f"Set exposure time to {time_ms} ms")

    def set_exposure_time(self, time_ms: int):
        """Set the exposure time for subsequent acquisitions.

        Args:
            time_ms (int): Exposure time in milliseconds (must be > 0)

        Notes:
            - This is a synchronous wrapper that schedules async execution
            - The new exposure time takes effect on the next measurement
            - Value is stored in daemon state and persists across measurements
        """
        # Schedule the async operation in the running event loop
        asyncio.create_task(self._set_exposure_time_async(time_ms))

    def get_exposure_time(self) -> int:
        """Get the current exposure time.

        Returns:
            int: Current exposure time in milliseconds
        """
        return self._state["exposure_time"]

    def is_camera_open(self) -> bool:
        """Check if the camera is currently open and operational.

        Returns:
            bool: True if camera is initialized and open, False otherwise
        """
        return self._ccd is not None and self._ccd.is_open
    
    async def verify_camera_responsive(self) -> bool:
        """Verify that the camera is actually responsive by attempting communication.

        Returns:
            bool: True if camera responds to commands, False otherwise

        Notes:
            Uses a 5-second timeout to detect unresponsive cameras.
            First tries a lightweight check (chip temperature), then falls back to configuration.
            This is more reliable than just checking the is_open flag.
            Logs exceptions at debug level to avoid spam during regular monitoring.
        """
        # Quick checks before attempting communication
        if not self._initialized:
            self.logger.debug("Camera not responsive: not initialized")
            return False
        
        if self._ccd is None:
            self.logger.debug("Camera not responsive: _ccd is None")
            return False
            
        if not self._ccd.is_open:
            self.logger.debug("Camera not responsive: is_open = False")
            return False
        
        # Try a lightweight operation first (chip temperature is fast)
        try:
            self.logger.debug("Attempting to get chip temperature for quick responsiveness check...")
            temp = await asyncio.wait_for(self._ccd.get_chip_temperature(), timeout=3.0)
            self.logger.debug(f"Camera responsive - chip temperature: {temp}°C")
            return True
        except asyncio.TimeoutError:
            self.logger.debug("Chip temperature check timed out after 3 seconds, trying configuration...")
        except Exception as e:
            error_msg = str(e).lower()
            # If "not open" error, the camera state is inconsistent - try to reopen
            if "not open" in error_msg:
                self.logger.warning(f"Camera reports 'not open' despite is_open=True. Attempting recovery...")
                try:
                    # Mark as uninitialized so rediscovery will try to reconnect
                    self._initialized = False
                    return False
                except Exception:
                    pass
            self.logger.debug(f"Chip temperature check failed ({type(e).__name__}: {e}), trying configuration...")
        
        # Fallback: try get_configuration with longer timeout
        try:
            self.logger.debug("Attempting to get camera configuration for responsiveness check...")
            config = await asyncio.wait_for(self._ccd.get_configuration(), timeout=5.0)
            self.logger.debug("Camera configuration retrieved successfully - camera is responsive")
            return True
        except asyncio.TimeoutError:
            self.logger.warning(f"Camera not responsive: timeout after 5 seconds")
            return False
        except Exception as e:
            error_msg = str(e).lower()
            # If "not open" error, the camera state is inconsistent - mark for reconnection
            if "not open" in error_msg:
                self.logger.warning(f"Camera reports 'not open' despite is_open=True. Marking for reconnection.")
                self._initialized = False
            else:
                self.logger.warning(f"Camera not responsive: {type(e).__name__}: {e}")
            return False

    def get_last_error(self) -> str:
        """Get the last error message from a failed measurement.

        Returns:
            str | None: Error message string, or None if no error occurred

        Notes:
            Error is automatically cleared at the start of each new measurement.
        """
        return self._state.get("last_error")

    def clear_last_error(self):
        """Clear the last error message from state.

        Use this to manually reset the error state without triggering a new measurement.
        """
        self._state["last_error"] = None

    def get_detected_cameras(self) -> List[Dict[str, Any]]:
        """Get information about all detected CCD cameras.

        Returns:
            List[Dict[str, Any]]: List of camera info dictionaries with keys:
                - index (int): Device index
                - is_open (bool): Whether the camera is currently open
                - count (int): Total number of detected cameras

        Notes:
            - Returns cameras discovered during daemon initialization
            - To detect newly connected cameras, restart the daemon
            - Does not re-scan to avoid interfering with event loop
        """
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

# yaqd-synapse-plus

[![PyPI](https://img.shields.io/pypi/v/yaqd-synapse-plus)](https://pypi.org/project/yaqd-synapse-plus)
[![Conda](https://img.shields.io/conda/vn/conda-forge/yaqd-synapse-plus)](https://anaconda.org/conda-forge/yaqd-synapse-plus)
[![yaq](https://img.shields.io/badge/framework-yaq-orange)](https://yaq.fyi/)
[![black](https://img.shields.io/badge/code--style-black-black)](https://black.readthedocs.io/)
[![ver](https://img.shields.io/badge/calver-YYYY.M.MICRO-blue)](https://calver.org/)
[![log](https://img.shields.io/badge/change-log-informational)](https://github.com/yaq-project/yaqd-synapse-plus/-/blob/main/CHANGELOG.md)

**yaq daemon for controlling Horiba Synapse Plus CCD cameras for spectroscopy applications.**

This package provides a standardized [yaq](https://yaq.fyi/) interface for acquiring spectroscopic measurements from Horiba Synapse Plus CCD cameras. It handles device initialization, measurement acquisition, and automatic data processing (2D image to 1D spectrum conversion).

## Features

- 🔌 **Async Device Management** - Non-blocking initialization and operation
- 📊 **Automatic Data Processing** - Converts 2D CCD images to 1D spectra via vertical binning
- ⚡ **Performance Optimization** - Configurable ROI, binning, and automatic speed/gain tuning
- 🛡️ **Robust Error Handling** - Camera responsiveness checks and graceful error recovery
- 🔧 **Flexible Configuration** - Exposure time, ROI, binning via config file or runtime API
- 📡 **yaq Protocol** - Standard sensor, measurement trigger, and daemon traits

## Installation

### From PyPI

```bash
pip install yaqd-synapse-plus
```

### From Conda

```bash
conda install -c conda-forge yaqd-synapse-plus
```

### Requirements

- Python 3.7+
- [horiba-sdk](https://pypi.org/project/horiba-sdk/) v1.0.0
- NumPy
- yaqd-core

## Configuration

Create a configuration file (e.g., `config.toml`):

```toml
[synapse-plus]
port = 39000                    # yaq daemon port
icl_ip = "127.0.0.1"           # Horiba ICL server IP
icl_port = "25010"             # Horiba ICL server port
device_index = 0               # CCD index if multiple cameras
exposure_time = 100            # Initial exposure time (ms)
y_binning = 1                  # Vertical binning: 1, 2, or 4
roi_height = 0                 # ROI height in pixels (0 = full chip)
```

### Configuration Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `port` | int | - | yaq daemon TCP port |
| `icl_ip` | string | `"127.0.0.1"` | Horiba ICL server IP address |
| `icl_port` | string | `"25010"` | Horiba ICL server port |
| `device_index` | int | `0` | Camera index if multiple connected |
| `exposure_time` | int | `100` | Initial exposure time in milliseconds |
| `y_binning` | int | `1` | Vertical binning factor (1, 2, or 4) |
| `roi_height` | int | `0` | ROI height in pixels (0 = full chip) |

## Usage

### Starting the Daemon

```bash
yaqd-synapse-plus --config config.toml
```

Or using the entry point directly:

```bash
python -m yaqd_synapse_plus --config config.toml
```

### Python Client Example

```python
import yaqc

# Connect to the daemon
client = yaqc.Client(port=39000)

# Check if camera is open
print(f"Camera open: {client.is_camera_open()}")

# Set exposure time (milliseconds)
client.set_exposure_time(500)
print(f"Exposure time: {client.get_exposure_time()} ms")

# Trigger measurement
client.measure()

# Wait for measurement to complete
while client.busy():
    time.sleep(0.1)

# Get measured spectrum
data = client.get_measured()
spectrum = data["spectrum"]

# Spectrum is in yaq ndarray format:
# {
#   "shape": [n],           # Array dimensions
#   "typestr": "<f8",       # NumPy dtype string
#   "data": b"...",         # Binary data
#   "version": 1            # Format version
# }

# Convert to numpy array
import numpy as np
spectrum_array = np.frombuffer(
    spectrum["data"],
    dtype=spectrum["typestr"]
).reshape(spectrum["shape"])

print(f"Spectrum shape: {spectrum_array.shape}")
print(f"First 10 values: {spectrum_array[:10]}")
```

### Command-Line Usage

```bash
# Get daemon info
yaq get-info --port 39000

# Check if busy
yaq busy --port 39000

# Trigger measurement
yaq measure --port 39000

# Get measured data
yaq get-measured --port 39000
```

## API Reference

### Methods

#### `set_exposure_time(time_ms: int)`
Set the exposure time for subsequent acquisitions.

**Parameters:**
- `time_ms` (int): Exposure time in milliseconds

#### `get_exposure_time() -> int`
Get the current exposure time in milliseconds.

**Returns:** `int` - Current exposure time

#### `is_camera_open() -> bool`
Check if the camera is currently open and operational.

**Returns:** `bool` - True if camera is initialized and open

#### `get_last_error() -> str | None`
Get the last error message from a failed measurement.

**Returns:** `str | None` - Error message or None if no error

#### `clear_last_error()`
Clear the last error message from daemon state.

#### `get_detected_cameras() -> List[Dict]`
Get information about all detected CCD cameras.

**Returns:** `List[Dict]` - List of camera info dictionaries:
```python
[
    {
        "index": 0,
        "is_open": True,
        "count": 1
    }
]
```

### State Variables

| Variable | Type | Description |
|----------|------|-------------|
| `exposure_time` | int | Current exposure time (milliseconds) |
| `last_error` | str \| null | Last measurement error message |

### Channels

| Channel | Type | Description |
|---------|------|-------------|
| `spectrum` | ndarray | 1D spectrum (intensity vs. pixel) |

## How It Works

### Measurement Pipeline

1. **Initialization Check** - Ensures CCD device is initialized
2. **Responsiveness Verification** - Confirms camera is powered and connected
3. **Configuration Retrieval** - Gets chip dimensions and capabilities
4. **Performance Optimization** - Sets maximum readout speed and gain
5. **Acquisition Setup** - Configures ROI, binning, exposure time
6. **Data Acquisition** - Opens shutter and acquires data
7. **Data Processing** - Converts 2D image → 1D spectrum (vertical sum)
8. **Format Conversion** - Converts to yaq ndarray binary format

### Data Processing

The daemon automatically converts 2D CCD images to 1D spectra:

```python
# If CCD returns 2D image (e.g., 1024 x 256 pixels):
# Each column represents the spectrum at different vertical positions
# The daemon sums all rows to create a single 1D spectrum:

spectrum_1d = np.sum(image_2d, axis=0)  # Sum along vertical axis
# Result: 1D array of length 1024
```

### Performance Tuning

**Faster Acquisition:**
- Increase `y_binning` (2 or 4) - reduces readout time
- Decrease `roi_height` - reads fewer pixels
- Decrease `exposure_time` - shorter integration

**Better Signal:**
- Use `y_binning=1` for no binning loss
- Use `roi_height=0` for full chip
- Increase `exposure_time` for more photons

## Debugging

### Enable Debug Logging

Create `debug_run.py`:

```python
import logging
logging.basicConfig(level=logging.DEBUG)

from yaqd_synapse_plus import SynapsePlus
SynapsePlus.main()
```

### VSCode Debugging

The repository includes `.vscode/launch.json` with debug configurations:

1. Debug via debug_run.py
2. Debug via console script
3. Debug current file

## Links

- **Daemon Documentation:** https://yaq.fyi/daemons/synapse-plus
- **yaq Framework:** https://yaq.fyi/
- **Source Code:** https://github.com/yaq-project/yaqd-synapse-plus
- **Issue Tracker:** https://github.com/yaq-project/yaqd-synapse-plus/issues
- **PyPI:** https://pypi.org/project/yaqd-synapse-plus

## Maintainers

- Lior Segev (Weizmann Institute of Science)

## License

LGPL-3.0-only

---

**Note:** This package is currently in pre-alpha development (version 0.1.0). APIs may change.

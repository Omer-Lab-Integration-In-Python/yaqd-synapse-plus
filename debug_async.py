import asyncio
import sys
from pathlib import Path

# Add the package to the path
sys.path.insert(0, str(Path(__file__).parent))

from yaqd_synapse_plus._synapse_plus import SynapsePlus

async def main():
    """Debug script for testing async operations."""
    
    # Example config - adjust to match your setup
    config = {
        "icl_ip": "127.0.0.1",
        "icl_port": "25010",
        "device_index": 0,
        "exposure_time": 100,
        "y_binning": 1,
        "roi_height": 0
    }
    
    # Create daemon instance
    daemon = SynapsePlus("synapse", config, "config.toml")
    
    try:
        # Initialize device (this is where your error occurs)
        print("Initializing device...")
        await daemon._initialize_device()
        
        # You can set breakpoints here and interact with the daemon
        print("Device initialized successfully")
        
        # Example: trigger a measurement
        # await daemon.measure()
        
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # Clean up
        await daemon.close()

if __name__ == "__main__":
    # Run the async main function
    asyncio.run(main())

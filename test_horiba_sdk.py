import asyncio
from horiba_sdk.devices.device_manager import DeviceManager


async def main():
    """Test script to connect to ICL and open a camera using horiba_sdk."""
    
    print("Initializing DeviceManager...")
    # Create the device manager
    device_manager = DeviceManager(
        start_icl=True,          # Start ICL if not running
        icl_ip="127.0.0.1",      # Local ICL instance
        icl_port="25010",        # Default ICL port
        enable_binary_messages=True,
        enable_logging=True
    )
    
    try:
        # Start the device manager
        print("Starting DeviceManager...")
        await device_manager.start()
        print("DeviceManager started successfully!")
        
        # Discover all connected devices
        print("\nDiscovering devices...")
        await device_manager.discover_devices()
        print("Device discovery complete!")
        
        # Get list of CCDs
        ccds = device_manager.charge_coupled_devices
        print(f"\nFound {len(ccds)} CCD device(s)")
        
        if not ccds:
            print("No CCD devices found. Make sure the camera is connected and powered on.")
            return
        
        # List all discovered cameras
        for i, ccd in enumerate(ccds):
            print(f"\nCamera {i}:")
            print(f"  ID: {ccd.id}")
            print(f"  Is Open: {ccd.is_open}")
        
        # Open the first camera
        print(f"\nOpening camera 0...")
        ccd = ccds[0]
        await ccd.open()
        print(f"Camera opened successfully!")
        print(f"  Is Open: {ccd.is_open}")
        
        # Get some basic info about the camera
        print("\nGetting camera configuration...")
        config = await ccd.get_configuration()
        print(f"Configuration: {config}")
        
        # Get chip size
        chip_size = await ccd.get_chip_size()
        print(f"\nChip size: {chip_size}")
        
        # Get current exposure time
        exposure = await ccd.get_exposure_time()
        print(f"Current exposure time: {exposure} ms")
        
        # Close the camera
        print("\nClosing camera...")
        await ccd.close()
        print("Camera closed successfully!")
        
    except Exception as e:
        print(f"\nError: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        
    finally:
        # Stop the device manager
        print("\nStopping DeviceManager...")
        #await device_manager.stop()
        print("DeviceManager stopped.")


if __name__ == "__main__":
    print("=" * 60)
    print("Horiba SDK - ICL Connection and Camera Open Test")
    print("=" * 60)
    asyncio.run(main())
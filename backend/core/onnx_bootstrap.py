"""Start the bundled classifier with only its own Python and package paths."""
import runpy
import sys

backend, *packages = sys.argv[1:]
sys.path[:0] = [backend, *packages]
sys.argv = ["core.onnx_subprocess"]
runpy.run_module("core.onnx_subprocess", run_name="__main__")

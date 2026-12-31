#!/usr/bin/env python3
"""Package mi/ as a Carbon application: python3 car.py <output .car>

Every API is shipped with the OpenAPI definition as "<API name>_swagger" metadata. That is where the JWT handler gets
the scopes of each operation. An API file copied to the server on its own has no definition, and then the handler
accepts any valid token without looking at scopes.
"""
import pathlib
import sys
import zipfile

HERE = pathlib.Path(__file__).resolve().parent / "mi"
V = "1.0.0"


def dependencies(names):
    rows = "".join(f'<dependency artifact="{n}" version="{V}" include="true" serverRole="EnterpriseIntegrator"/>' for n in names)
    return f'<artifacts><artifact name="authzlab" version="{V}" type="carbon/application">{rows}</artifact></artifacts>'


def artifact(name, kind, file):
    return (f'<artifact name="{name}" version="{V}" type="synapse/{kind}" serverRole="EnterpriseIntegrator">'
            f"<file>{file}</file></artifact>")


apis = sorted((HERE / "api").glob("*.xml"))
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as car:
    names = [a.stem for a in apis]
    car.writestr("artifacts.xml", dependencies(names))
    # Micro Integrator 4.6 reads metadata.xml instead of artifacts.xml when it is there, so it has to list the APIs too.
    car.writestr("metadata.xml", dependencies(names + [f"{n}_swagger" for n in names]))
    car.writestr("metadata/", "")            # the server's unpacker needs the folder entries
    for a in apis:
        meta = f"{a.stem}_swagger"
        car.writestr(f"{a.stem}_{V}/", "")
        car.writestr(f"metadata/{meta}_{V}/", "")
        car.writestr(f"{a.stem}_{V}/artifact.xml", artifact(a.stem, "api", f"{a.stem}-{V}.xml"))
        car.write(a, f"{a.stem}_{V}/{a.stem}-{V}.xml")
        car.writestr(f"metadata/{meta}_{V}/artifact.xml", artifact(meta, "metadata", f"{meta}-{V}.yaml"))
        car.write(HERE / "orders.openapi.yaml", f"metadata/{meta}_{V}/{meta}-{V}.yaml")

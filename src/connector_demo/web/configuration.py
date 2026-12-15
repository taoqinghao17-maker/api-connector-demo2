"""Normalize values once for Studio, agent validation and real sync jobs."""
import copy
import json


def normalize_configuration(parameters, values):
    if not isinstance(values, dict):
        raise ValueError("数据源的连接参数无效，请在数据源中修改并调试发布。")
    if not parameters:  # Original Connector.update has no parameter declarations.
        return copy.deepcopy(values)
    configuration = {}
    for name, definition in parameters.items():
        kind = definition.get("type", "string")
        value = values.get(name, definition.get("default") if kind != "secret" else None)
        if value is None or (isinstance(value, str) and not value.strip()):
            if definition.get("required"):
                raise ValueError("请在数据源中填写连接参数并调试发布：" + str(definition.get("label") or name))
            continue
        expected = {"string": str, "secret": str, "integer": int, "boolean": bool}[kind]
        if type(value) is not expected or (kind == "integer" and abs(value) > 9007199254740991):
            raise ValueError("连接参数类型不正确：" + name)
        if isinstance(value, str) and len(value) > 16000:
            raise ValueError("连接参数过长：" + name)
        configuration[name] = value
    if len(json.dumps(configuration, ensure_ascii=False)) > 65536:
        raise ValueError("连接参数总长度过大。")
    return configuration

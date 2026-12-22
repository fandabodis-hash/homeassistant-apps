# Agent 0.1.247 — three-way valve install bindings

**Agent:** 0.1.247  
**Law:** unchanged 0.1.246 three-way mixer law

A heat-pump install that includes the valve stores four roles and the
transport (`zigbee` or `modbus_rtu`). The Agent arms that instance and
runs the 0.1.246 law. Units without a valve instance stay idle.

00013 keeps its Sonoff facade. Midea 00019 control is unchanged.
0.1.243 stays reserved by open PR #113.

Do not deploy without approval. Git/PR only.

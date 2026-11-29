# The voice channel into the ESP-Claw root agent (RTR-03): a pure request/drain/policy core (host
# tested) and the IDF glue added in plan 03-07 task 3. No idf_component.yml, so dependencies.lock
# stays honoured.
idf_component_register(SRCS "ma_agent_core.c" INCLUDE_DIRS "include")

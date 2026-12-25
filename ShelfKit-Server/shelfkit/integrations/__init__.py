"""The smart home: tags as devices in Home Assistant and Gladys, and fields that follow a value.

    service.py        Integrations: the one object App holds; settings, threads, the way in
    discovery.py      what a tag looks like on MQTT (pure functions)
    mqtt.py           the connection to the broker
    homeassistant.py  reading values from Home Assistant for linked fields
    pacer.py          how often a tag may get a new picture from outside
    web.py            /api/integrations*

Nothing here can flash, update, wipe, rename or delete a tag, or change its radio: there is no
code for it, and it should stay that way. Documentation/integrations.md has the topics.
"""

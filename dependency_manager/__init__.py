"""Mod Organizer 2 plugin: record and enforce dependencies between mods."""

from .plugin import DependencyManagerPlugin


def createPlugin():
    return DependencyManagerPlugin()

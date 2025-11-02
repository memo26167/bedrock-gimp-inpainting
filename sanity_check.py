#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
import gi
gi.require_version('Gimp', '3.0')
from gi.repository import Gimp, GLib

def _(m): return GLib.dgettext(None, m)

class AIProbe(Gimp.PlugIn):
    def do_query_procedures(self):
        return ['python-fu-ai-probe']

    def do_create_procedure(self, name):
        p = Gimp.ImageProcedure.new(self, name, Gimp.PDBProcType.PLUGIN, self.run, None)
        p.set_image_types("*")
        p.set_menu_label(_("Hello (probe)"))
        p.add_menu_path("<Image>/Filters/AI")
        p.set_documentation(_("Probe"), _("Probe"), name)
        return p

    def run(self, procedure, run_mode, image, drawables, config, run_data):
        Gimp.message("GIMP 3 plug-in is registering and running fine ✅")
        return procedure.new_return_values(Gimp.PDBStatusType.SUCCESS, GLib.Error())

Gimp.main(AIProbe.__gtype__, sys.argv)

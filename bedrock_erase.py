#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import tempfile
import subprocess

import gi
gi.require_version('Gimp', '3.0')
from gi.repository import Gimp, GLib, GObject  # minimal at import time

def _(m): return GLib.dgettext(None, m)

# ---- Defaults you can tweak ----
DEFAULT_PYTHON = "/home/memo/Proyectos/gimp2.10-plugins/inpainting_bedrock/.venv/bin/python"
DEFAULT_HELPER = "/home/memo/Proyectos/gimp2.10-plugins/inpainting_bedrock/src/bedrock_inpaint.py"
DEFAULT_MODEL  = "us.stability.stable-image-erase-object-v1:0"
DEFAULT_PROFILE= "genai"
DEFAULT_CONFIG = "/home/memo/.aws/config"

class BedrockErase(Gimp.PlugIn):
    # Silence “set_i18n()” warning
    def set_i18n(self, procedure): return False

    def do_query_procedures(self):
        return ["python-fu-bedrock-erase"]

    def do_create_procedure(self, name):
        proc = Gimp.ImageProcedure.new(self, name, Gimp.PDBProcType.PLUGIN, self.run, None)
        proc.set_image_types("*")
        proc.set_sensitivity_mask(Gimp.ProcedureSensitivityMask.DRAWABLE)
        proc.set_documentation(_("Erase/inpaint via Amazon Bedrock"),
                               _("Sends base + mask to Bedrock and imports the result."),
                               name)
        proc.set_attribution("You", "You", "2025")
        proc.set_menu_label(_("Erase with Bedrock BY MEMO SI SEÑORES"))
        proc.add_menu_path("<Image>/Filters/AI")
        return proc

    def run(self, procedure, run_mode, image, drawables, config, run_data):
        if len(drawables) != 1:
            err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(), _("Select exactly one MASK layer."), 0)
            return procedure.new_return_values(Gimp.PDBStatusType.CALLING_ERROR, err)
        mask_layer = drawables[0]

        # Collect parameters
        helper_path = DEFAULT_HELPER
        model_id    = DEFAULT_MODEL
        prompt      = ""
        neg_prompt  = ""
        aws_profile = DEFAULT_PROFILE
        aws_config  = DEFAULT_CONFIG

        if run_mode == Gimp.RunMode.INTERACTIVE:
            # Build a tiny Gtk dialog to get values
            try:
                gi.require_version('GimpUi', '3.0')
                from gi.repository import GimpUi
                gi.require_version('Gtk', '3.0')
                from gi.repository import Gtk
                GimpUi.init("bedrock-erase")

                dialog = GimpUi.Dialog(use_header_bar=True, title=_("Erase with Bedrock…"), role="bedrock-erase")
                dialog.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
                dialog.add_button(_("_OK"), Gtk.ResponseType.OK)

                grid = Gtk.Grid(column_spacing=8, row_spacing=6, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
                dialog.get_content_area().add(grid)

                def add_row(row, label, default_text, width=60, password=False):
                    lbl = Gtk.Label(label=label, xalign=0)
                    entry = Gtk.Entry()
                    entry.set_width_chars(width)
                    entry.set_text(default_text or "")
                    if password:
                        entry.set_visibility(False)
                    grid.attach(lbl,   0, row, 1, 1)
                    grid.attach(entry, 1, row, 1, 1)
                    return entry

                r = 0
                e_py = add_row(r, _("Python interpreter"), DEFAULT_PYTHON)
                r+=1
                e_helper = add_row(r, _("Helper path"), DEFAULT_HELPER)
                r+=1
                e_model  = add_row(r, _("Model ID"), DEFAULT_MODEL)
                r+=1
                e_prompt = add_row(r, _("Prompt (optional)"), "")
                r+=1
                e_neg    = add_row(r, _("Negative prompt (optional)"), "")
                r+=1
                e_prof   = add_row(r, _("AWS profile (optional)"), DEFAULT_PROFILE)
                r+=1
                e_cfg    = add_row(r, _("AWS config file (optional)"), DEFAULT_CONFIG)
                r+=1

                grid.show_all()
                resp = dialog.run()
                if resp != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return procedure.new_return_values(Gimp.PDBStatusType.CANCEL, GLib.Error())

                python_exe = e_py.get_text().strip() or DEFAULT_PYTHON
                helper_path = e_helper.get_text().strip()
                model_id    = e_model.get_text().strip() or DEFAULT_MODEL
                prompt      = e_prompt.get_text()
                neg_prompt  = e_neg.get_text()
                aws_profile = e_prof.get_text()
                aws_config  = e_cfg.get_text()
                dialog.destroy()
            except Exception as e:
                err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(), _("UI error: {}").format(e), 0)
                return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

        # Validate helper
        if not os.path.isfile(helper_path):
            err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(),
                                         _("Helper not found: {}").format(helper_path), 0)
            return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

        # Find a visible base layer below the mask
        layers = list(image.get_layers())
        try:
            idx = layers.index(mask_layer)
        except ValueError:
            err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(), _("Mask layer not in image."), 0)
            return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

        base_layer = None
        if idx + 1 < len(layers) and layers[idx + 1].get_visible():
            base_layer = layers[idx + 1]
        if base_layer is None:
            for lyr in reversed(layers):
                if lyr is not mask_layer and lyr.get_visible():
                    base_layer = lyr
                    break
        if base_layer is None:
            err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(),
                                         _("No visible base layer found below mask."), 0)
            return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

        # Temp files
        tmpdir   = tempfile.mkdtemp(prefix="gimp_bedrock_")
        base_png = os.path.join(tmpdir, "base.png")
        mask_png = os.path.join(tmpdir, "mask.png")
        out_png  = os.path.join(tmpdir, "out.png")

        try:
            # Export via GEGL
            gi.require_version('Gegl', '0.4'); from gi.repository import Gegl  # noqa: E702
            self._export_drawable_as_png(Gegl, base_layer, base_png)
            self._export_drawable_as_png(Gegl, mask_layer, mask_png)

            # Build helper cmd
            cmd = [python_exe, helper_path,
                   "--image", base_png, "--mask", mask_png, "--out", out_png,
                   "--model-id", model_id]
            if prompt.strip():
                cmd += ["--prompt", prompt]
            if neg_prompt.strip():
                cmd += ["--negative-prompt", neg_prompt]
            if aws_profile.strip():
                cmd += ["--aws-profile", aws_profile]
            if aws_config.strip():
                cmd += ["--aws-config", aws_config]

            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            stdout, stderr = proc.communicate()
            if proc.returncode != 0 or not os.path.isfile(out_png):
                msg = _("Helper failed.\nSTDOUT:\n{}\n\nSTDERR:\n{}").format(
                    stdout.decode("utf-8","ignore"), stderr.decode("utf-8","ignore"))
                err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(), msg, 0)
                return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

            # Import result as new layer
            pdb = Gimp.get_pdb()
            inserted = False
            if pdb.procedure_exists("gimp-file-load-layer"):
                gi.require_version('Gio', '2.0'); from gi.repository import Gio  # noqa: E702
                p = pdb.lookup_procedure("gimp-file-load-layer")
                cfg = p.create_config()
                cfg.set_property("run-mode", Gimp.RunMode.NONINTERACTIVE)
                cfg.set_property("image", image)
                cfg.set_property("file", Gio.File.new_for_path(out_png))
                res = p.run(cfg)
                if res.index(0) == Gimp.PDBStatusType.SUCCESS:
                    lyr = res.index(1)
                    if lyr:
                        lyr.set_name("Bedrock Erase Result")
                        image.insert_layer(lyr, None, 0)
                        inserted = True

            if not inserted:
                lyr = self._import_png_with_gegl(Gegl, image, out_png, "Bedrock Erase Result")
                image.insert_layer(lyr, None, 0)

            Gimp.displays_flush()
            return procedure.new_return_values(Gimp.PDBStatusType.SUCCESS, GLib.Error())

        except Exception as e:
            err = GLib.Error.new_literal(Gimp.PlugIn.error_quark(), str(e), 0)
            return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, err)

    # ---- helpers ----
    def _export_drawable_as_png(self, Gegl, drawable, path):
        graph = Gegl.Node()
        src   = graph.create_child("gegl:buffer-source")
        src.set_property("buffer", drawable.get_buffer())
        save  = graph.create_child("gegl:save")
        save.set_property("path", path)
        src.link(save)
        save.process()

    def _import_png_with_gegl(self, Gegl, image, path, layer_name):
        graph  = Gegl.Node()
        loader = graph.create_child("gegl:load")
        loader.set_property("path", path)
        outbuf = Gegl.Buffer()
        write  = graph.create_child("gegl:write-buffer")
        write.set_property("buffer", outbuf)
        loader.link(write)
        write.process()
        rect = outbuf.get_extent()
        return Gimp.Layer.new_from_buffer(
            image, outbuf, layer_name, rect.width, rect.height,
            image.get_base_type(), 100.0, Gimp.LayerMode.NORMAL
        )

Gimp.main(BedrockErase.__gtype__, sys.argv)

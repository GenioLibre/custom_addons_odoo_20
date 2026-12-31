# -*- coding: utf-8 -*-
"""Subida por trozos, posts duplicados, historias sin post_id y envío a S3."""

import os
import re
from unittest.mock import MagicMock, patch

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import HttpCase, TransactionCase, new_test_user
from odoo.tools import mute_logger

from odoo.addons.gl_geniolibre.models import project_task

TASK_LOGGER = "odoo.addons.gl_geniolibre.models.project_task"
UPLOAD_ID = "0123456789abcdef"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def _response(payload, status=200):
    response = MagicMock(status_code=status, ok=status < 400)
    response.json.return_value = payload
    return response


@tagged("post_install", "-at_install")
class TestChunkedUpload(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(
            cls.env, login="gl_upload_user",
            groups="base.group_user,project.group_project_user,gl_geniolibre.group_project_task_user",
        )
        cls.portal = new_test_user(cls.env, login="gl_upload_portal", groups="base.group_portal")

    def _send(self, data, offset, total, **kw):
        return self.url_open("/gl_geniolibre/upload_chunk", data={
            "csrf_token": self.csrf_token(), "upload_id": UPLOAD_ID, "offset": offset,
            "total": total, "filename": "vídeo.mp4", "mimetype": "video/mp4",
            "model": "project.task", "id": 0, **kw,
        }, files={"ufile": ("blob", data)})

    def _part_path(self, user):
        directory = self.env["ir.attachment"]._full_path("gl_upload")
        return os.path.join(directory, f"{user.id}-{UPLOAD_ID}.part")

    def test_chunks_become_one_attachment(self):
        self.authenticate("gl_upload_user", "gl_upload_user")
        first, second = os.urandom(3000), os.urandom(2000)
        self.assertEqual(self._send(first, 0, 5000).json(), {"received": 3000})
        # Se perdió la respuesta: repetir el trozo no daña el archivo.
        self.assertEqual(self._send(first, 0, 5000).json(), {"received": 3000})
        [data] = self._send(second, 3000, 5000).json()
        attachment = self.env["ir.attachment"].browse(data["id"])
        self.assertEqual(attachment.raw.content, first + second)
        self.assertEqual((attachment.name, attachment.mimetype), ("vídeo.mp4", "video/mp4"))
        self.assertEqual(attachment.create_uid, self.user)

    def test_bad_uploads_are_refused(self):
        self.authenticate("gl_upload_user", "gl_upload_user")
        self.assertEqual(self._send(b"x", 10, 20).status_code, 409)
        self.assertEqual(self._send(b"x", 0, 20, upload_id="../../etc/passwd").status_code, 400)
        self.assertEqual(self._send(b"x" * 30, 0, 20).status_code, 400)
        self.assertEqual(self._send(b"x", 0, 501 * 1024 * 1024).status_code, 413)
        self.assertFalse(os.path.exists(self._part_path(self.user)))

    def test_portal_cannot_upload(self):
        self.authenticate("gl_upload_portal", "gl_upload_portal")
        self.assertEqual(self._send(b"x", 0, 1).status_code, 403)
        self.assertFalse(os.path.exists(self._part_path(self.portal)))


@tagged("post_install", "-at_install")
class TestPostFixes(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente posts", "facebook_page_id": "PAGE", "instagram_page_id": "IG",
            "facebook_page_access_token": "fb-secret",
        })
        cls.networks = {n.name: n for n in cls.env["red.social"].search([])}
        cls.startClassPatcher(patch.object(type(cls.env["ir.cron"]), "_commit_progress", MagicMock(return_value=60.0)))
        cls.startClassPatcher(patch.object(type(cls.env["project.task"]), "_send_admin_flow_failure_email", MagicMock()))

    def _task(self, networks, **vals):
        return self.env["project.task"].create({
            "name": "Post", "partner_id": self.partner.id, "post_estado": "Procesando",
            "red_social_ids": [Command.set([self.networks[n].id for n in networks])], **vals,
        })

    def test_attachments_can_be_removed(self):
        files = self.env["ir.attachment"].create([{"name": f"{i}.jpg", "raw": b"foto%d" % i} for i in range(3)])
        for command in ([Command.unlink(files[0].id)], [Command.set([])], [Command.delete(files[2].id)]):
            files = files.exists()
            task = self._task([], tipo="feed", post_estado="Pendiente", adjuntos_ids=[Command.set(files.ids)])
            task.write({"adjuntos_ids": command})
            self.assertEqual(task.attachment_line_ids.attachment_id, task.adjuntos_ids)
        single = self._task([], tipo="feed", post_estado="Pendiente", adjuntos_ids=[Command.set(files[0].ids)])
        single.write({"adjuntos_ids": [Command.unlink(files[0].id)]})
        self.assertFalse(single.attachment_line_ids)

    def test_instagram_failure_keeps_facebook_post(self):
        task = self._task(
            ["Facebook", "Instagram"], tipo="feed", fb_post_id='["111"]', fb_estado="Procesando",
            inst_post_id="222", ig_estado="Procesando",
        )
        with patch.object(project_task.requests, "post", return_value=_response({"id": "PAGE_999"})) as post, \
                patch.object(project_task, "_request_with_retries", return_value=_response({"status_code": "ERROR"})), \
                mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_check_processing_posts()
            self.assertEqual((task.fb_post_id, task.fb_estado), ("PAGE_999", "Publicado"))
            self.assertEqual((task.ig_estado, task.post_estado), ("Error", "Error"))
            self.assertIn("Instagram", task.message_ids[:1].body)
            task.revisar_post()
            self.assertEqual(post.call_count, 1, "Facebook no debe publicarse dos veces")

    def test_facebook_reel_finishes_after_instagram_failure(self):
        self.startPatcher(patch.object(project_task, "get_video_duration_ffprobe", return_value=7))
        video = self.env["ir.attachment"].create({"name": "v.mp4", "raw": b"video", "mimetype": "video/mp4"})
        task = self._task(
            ["Facebook", "Instagram"], tipo="video_reels", fb_video_id="V1", fb_estado="Procesando",
            inst_post_id="222", ig_estado="Procesando", state="03_approved",
            adjuntos_ids=[Command.set(video.ids)],
        )
        phase = {"status": "in_progress"}

        def fake_get(method, url, **kw):
            if url.endswith("/222"):
                return _response({"status_code": "ERROR"})
            if url.endswith("/V1"):
                return _response({"status": {"uploading_phase": phase}, "permalink_url": "/reel/V1/"})
            return _response({"permalink_url": "/reel/V1/"})

        Task = self.env["project.task"]
        with patch.object(project_task, "_request_with_retries", side_effect=fake_get), \
                patch.object(project_task.requests, "get", side_effect=lambda url, **kw: fake_get("GET", url, **kw)), \
                patch.object(project_task.requests, "post", return_value=_response({"post_id": "P1"})) as post, \
                mute_logger(TASK_LOGGER):
            Task._cron_check_processing_posts()
            self.assertEqual((task.ig_estado, task.fb_estado, task.post_estado), ("Error", "Revisando", "Procesando"))
            self.assertIn("Instagram", task.message_ids[:1].body)
            phase["status"] = "complete"
            for _i in range(3):
                Task._cron_check_processing_posts()
        self.assertEqual((task.fb_post_id, task.fb_estado), ("P1", "Publicado"))
        self.assertEqual(post.call_count, 1)
        self.assertEqual((task.post_estado, task.state), ("Error", "01_in_progress"))

    def _publish_story(self, task, finish, status=200):
        answers = [_response({"video_id": "V1", "upload_url": "https://up"}), _response({"success": True}),
                   _response(finish, status)]
        with patch.object(project_task.requests, "post", side_effect=answers):
            task.publish_on_facebook(["https://s3/video.mp4"], "")

    def test_story_without_post_id_is_checked_until_published(self):
        task = self._task(["Facebook"], tipo="video_stories")
        self._publish_story(task, {"success": True})
        self.assertEqual(task.fb_estado, "Procesando")
        for phase, expected in (("in_progress", "Procesando"), ("complete", "Publicado")):
            answer = _response({"status": {"video_status": "ready", "publishing_phase": {"status": phase}}})
            with patch.object(project_task, "_request_with_retries", return_value=answer):
                self.env["project.task"]._cron_check_processing_posts()
            self.assertEqual(task.post_estado, expected)
        self.assertTrue(task.fb_post_url)

    def test_story_errors_are_shown(self):
        task = self._task(["Facebook"], tipo="video_stories")
        with self.assertRaisesRegex(ValidationError, "Permiso"):
            self._publish_story(task, {"error": {"message": "Permiso denegado"}}, 400)
        # assertRaises deshace lo escrito: se repone el video subido.
        task.write({"fb_video_id": "V1", "fb_estado": "Procesando"})
        answer = _response({"status": {"video_status": "error"}})
        with patch.object(project_task, "_request_with_retries", return_value=answer), mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_check_processing_posts()
        self.assertEqual((task.fb_estado, task.post_estado), ("Error", "Error"))
        self.assertTrue(task.fb_error)

    def test_s3_reads_video_from_disk(self):
        content = os.urandom(100000)
        video = self.env["ir.attachment"].create({"name": "v.mp4", "raw": content, "mimetype": "video/mp4"})
        video.invalidate_recordset()
        sent = {}

        def upload(stream, bucket, key, ExtraArgs, Config):
            sent.update(bucket=bucket, key=key, type=ExtraArgs["ContentType"], name=stream.name, data=stream.read())

        with patch.object(project_task.boto3, "client") as client:
            client.return_value.upload_fileobj.side_effect = upload
            [url] = project_task.upload_files_to_s3(video, "k", "s", "bucket")
        self.assertEqual(sent["data"], content)
        self.assertEqual(sent["type"], "video/mp4")
        self.assertEqual(sent["name"], video._full_path(video.store_fname))
        self.assertTrue(re.fullmatch(r"https://bucket\.s3\.us-east-2\.amazonaws\.com/media_.+\.mp4", url))
        self.assertEqual(project_task._s3_custom_url(url, "https://cdn/"), f"https://cdn/{sent['key']}")

    def _scheduled_task(self):
        self.startPatcher(patch.object(project_task, "upload_files_to_s3", return_value=["https://s3/a.jpg"]))
        self.startPatcher(patch.object(project_task, "verify_public_media_url", return_value=(True, None)))
        photo = self.env["ir.attachment"].create({"name": "a.jpg", "raw": b"foto", "mimetype": "image/jpeg"})
        task = self._task(
            ["Facebook", "Instagram"], tipo="feed", post_estado="Programado", state="03_approved",
            adjuntos_ids=[Command.set(photo.ids)],
        )
        self.mail = type(task)._send_admin_flow_failure_email
        self.mail.reset_mock()
        return task

    def test_all_networks_fail_sends_one_mail_and_keeps_each_error(self):
        task = self._scheduled_task()

        def fail(url, **kw):
            if url.endswith("/PAGE/photos"):
                return _response({"error": {"message": "Foto rechazada", "code": 1}}, 400)
            return _response({"error": {
                "message": "User access is restricted", "code": 25, "error_subcode": 2207050}}, 400)

        with patch.object(project_task.requests, "post", side_effect=fail), mute_logger(TASK_LOGGER):
            with self.assertRaisesRegex(ValidationError, "Cuenta restringida"):
                task.publicar_post()
            self.assertEqual(self.mail.call_count, 1)
            self.assertEqual(task.post_estado, "Programado")
            self.mail.reset_mock()
            self.env["project.task"]._cron_publish_scheduled_posts()
        self.assertEqual(self.mail.call_count, 1)
        self.assertEqual((task.post_estado, task.fb_estado, task.ig_estado), ("Error", "Error", "Error"))
        self.assertIn("Foto rechazada", task.fb_error)
        self.assertNotIn("restringida", task.fb_error)
        self.assertIn("Cuenta restringida", task.ig_error)

    def test_one_network_fails_sends_one_mail(self):
        task = self._scheduled_task()

        def answer(url, **kw):
            if url.endswith("/PAGE/photos"):
                return _response({"id": "F1"})
            return _response({"error": {"message": "(#10) Application does not have permission", "code": 10}}, 400)

        with patch.object(project_task.requests, "post", side_effect=answer), mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_publish_scheduled_posts()
        self.assertEqual(self.mail.call_count, 1)
        self.assertEqual((task.post_estado, task.fb_estado, task.ig_estado), ("Procesando", "Procesando", "Error"))
        self.assertIn("no está vinculado", task.ig_error)

    def test_failure_before_networks_sends_one_mail(self):
        task = self._scheduled_task()
        with patch.object(project_task, "upload_files_to_s3", side_effect=ValidationError("S3 caído")), \
                mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_publish_scheduled_posts()
        self.assertEqual(self.mail.call_count, 1)
        self.assertEqual((task.post_estado, task.fb_error, task.ig_error), ("Error", "S3 caído", "S3 caído"))

    def test_review_failure_sends_one_mail(self):
        task = self._task(["Instagram"], tipo="feed", inst_post_id="222", ig_estado="Procesando")
        mail = type(task)._send_admin_flow_failure_email
        mail.reset_mock()
        with patch.object(project_task, "_request_with_retries", return_value=_response({"status_code": "ERROR"})), \
                mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_check_processing_posts()
        self.assertEqual(mail.call_count, 1)
        self.assertEqual(task.post_estado, "Error")

    def test_busy_task_never_calls_the_networks(self):
        task = self._task(["Facebook"], tipo="feed", fb_post_id='["111"]', fb_estado="Procesando")
        waiting = self._scheduled_task()
        with patch.object(type(task), "_lock_publication", return_value=False), \
                patch.object(project_task.requests, "post") as post:
            self.assertIn("Ya se está revisando", task.revisar_post()["params"]["message"])
            self.assertIn("Ya se está publicando", waiting.publicar_post()["params"]["message"])
            self.env["project.task"]._cron_check_processing_posts()
            self.env["project.task"]._cron_publish_scheduled_posts()
        post.assert_not_called()
        self.assertEqual((task.fb_estado, waiting.post_estado), ("Procesando", "Programado"))

    def test_cron_skips_task_that_changed_meanwhile(self):
        first, second = [
            self._task(["Facebook"], tipo="feed", fb_post_id='["111"]', fb_estado="Procesando") for _ in range(2)]
        reviewed = []

        def review(task, from_cron=False):
            # Mientras el cron revisa una, el botón termina la otra.
            reviewed.append(task)
            (first + second - task).post_estado = "Publicado"

        with patch.object(type(first), "revisar_post", review):
            self.env["project.task"]._cron_check_processing_posts()
        self.assertEqual(len([t for t in reviewed if t in first + second]), 1)

    def test_published_post_is_not_sent_again(self):
        task = self._task(
            ["Facebook"], tipo="feed", fb_post_id="PAGE_1", fb_estado="Publicado", fb_post_url="https://fb/1")
        sent = self._scheduled_task()
        sent.post_estado = "Procesando"
        with patch.object(project_task.requests, "post") as post:
            task.revisar_post()
            self.assertIn("ya se envió", sent.publicar_post()["params"]["message"])
        post.assert_not_called()
        self.assertEqual(task.post_estado, "Publicado")

    def test_facebook_400_shows_the_reason(self):
        task = self._task(["Facebook"], tipo="feed", fb_post_id='["111"]', fb_estado="Procesando")
        answer = _response({"error": {
            "message": "Photo already posted access_token=x&access_token=SECRETO", "code": 100,
            "error_subcode": 1234}}, 400)
        with patch.object(project_task.requests, "post", return_value=answer), mute_logger(TASK_LOGGER):
            task.revisar_post()
        self.assertEqual((task.post_estado, task.fb_estado), ("Error", "Error"))
        for text in ("Photo already posted", "código 100", "subcódigo 1234", "HTTP 400"):
            self.assertIn(text, task.fb_error)
        self.assertNotIn("SECRETO", task.fb_error)

    def test_retry_only_publishes_missing_networks(self):
        task = self._scheduled_task()
        task.write({
            "post_estado": "Error", "fb_estado": "Publicado", "fb_post_id": "PAGE_1", "fb_post_url": "https://fb/1",
            "ig_estado": "Error", "ig_error": "Cuenta restringida",
        })
        notice = task.programar_post()
        self.assertIn("no se repite: Facebook", notice["params"]["message"])
        self.assertEqual((task.post_estado, task.fb_estado, task.ig_estado, task.ig_error),
                         ("Programado", "Publicado", "Programado", False))
        with patch.object(project_task.requests, "post", return_value=_response({"id": "IG9"})) as post:
            self.env["project.task"]._cron_publish_scheduled_posts()
        self.assertEqual([c.args[0].rsplit("/", 2)[1:] for c in post.call_args_list], [["IG", "media"]])
        self.assertEqual((task.post_estado, task.fb_estado, task.fb_post_id), ("Procesando", "Publicado", "PAGE_1"))
        self.assertEqual((task.ig_estado, task.inst_post_id), ("Procesando", "IG9"))

    def test_retry_failure_keeps_published_network(self):
        task = self._scheduled_task()
        task.write({"fb_estado": "Revisando", "ig_estado": "Error"})
        with patch.object(project_task, "upload_files_to_s3", side_effect=ValidationError("S3 caído")), \
                mute_logger(TASK_LOGGER):
            self.env["project.task"]._cron_publish_scheduled_posts()
        self.assertEqual((task.post_estado, task.fb_estado, task.ig_estado), ("Error", "Revisando", "Error"))
        self.assertFalse(task.fb_error)

    def test_nothing_left_to_publish(self):
        task = self._scheduled_task()
        task.write({"post_estado": "Pendiente", "fb_estado": "Publicado", "ig_estado": "Publicado"})
        with patch.object(project_task.requests, "post") as post:
            self.assertIn("No se envía otra vez", task.publicar_post()["params"]["message"])
            self.env["project.task"]._cron_check_processing_posts()
        post.assert_not_called()
        self.assertEqual(task.post_estado, "Publicado")

    def test_copy_publishes_everywhere(self):
        task = self._scheduled_task()
        task.write({"fb_estado": "Publicado", "ig_estado": "Publicado"})
        self.assertEqual(set(task.copy()._networks_to_publish()), {"Facebook", "Instagram"})

    def test_tiktok_unknown_status_is_not_an_error(self):
        task = self._task(["TikTok"], tipo="video_reels", tiktok_post_id="T1", tt_estado="Revisando")
        with patch.object(type(self.partner), "_tiktok_fresh_token", return_value="x"), \
                patch.object(project_task, "_request_with_retries", return_value=_response({}, 503)):
            task.revisar_post()
        self.assertEqual((task.tt_estado, task.post_estado), ("Revisando", "Procesando"))

    def test_reel_cover_failure_keeps_reel_published(self):
        task = self._task(
            ["Facebook"], tipo="video_reels", fb_video_id="V1", fb_estado="Revisando",
            imagen_portada=PIXEL)

        def answer(url, **kw):
            if url.endswith("/thumbnails"):
                return _response({"error": {"message": "Portada mala", "code": 1}}, 400)
            return _response({"post_id": "R1"})

        with patch.object(project_task.requests, "post", side_effect=answer), \
                patch.object(project_task.requests, "get", return_value=_response({"permalink_url": "https://fb/r"})), \
                patch.object(project_task, "_request_with_retries", return_value=_response(
                    {"status": {"uploading_phase": {"status": "complete"}}})):
            task.revisar_post()
        self.assertEqual((task.fb_estado, task.post_estado, task.fb_post_url),
                         ("Publicado", "Publicado", "https://fb/r"))
        self.assertIn("Portada mala", "".join(task.message_ids.mapped("body")))

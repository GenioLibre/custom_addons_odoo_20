<?php
/**
 * Plugin Name:       GL SEO Connector
 * Description:       Conecta WordPress con el módulo Odoo SEO de GenioLibre: lectura de contenido y edición segura de metas Yoast SEO o Rank Math, alt de imágenes, robots.txt y llms.txt.
 * Version:           1.2.0
 * Requires at least: 6.2
 * Requires PHP:      7.4
 * Author:            GenioLibre
 * Author URI:        https://geniolibre.com
 * License:           GPL-2.0-or-later
 * Text Domain:       gl-seo-connector
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

final class GL_SEO_Connector {

	const VERSION   = '1.2.0';
	const NS        = 'gl-seo/v1';
	const OPT_EXTRA = 'gl_seo_robots_extra';
	const OPT_AI    = 'gl_seo_ai_policy';
	const OPT_LLMS  = 'gl_seo_llms';

	/** Bots de IA: true = entrenamiento, false = búsqueda / acción del usuario. */
	const AI_BOTS = array(
		'GPTBot'             => true,
		'OAI-SearchBot'      => false,
		'ChatGPT-User'       => false,
		'ClaudeBot'          => true,
		'anthropic-ai'       => true,
		'Claude-SearchBot'   => false,
		'Claude-User'        => false,
		'Google-Extended'    => true,
		'Applebot-Extended'  => true,
		'PerplexityBot'      => false,
		'Perplexity-User'    => false,
		'CCBot'              => true,
		'Bytespider'         => true,
		'meta-externalagent' => true,
	);

	public static function init() {
		add_action( 'rest_api_init', array( __CLASS__, 'routes' ) );
		add_filter( 'robots_txt', array( __CLASS__, 'robots_txt' ), 99, 2 );
		add_action( 'parse_request', array( __CLASS__, 'serve_llms' ), 0 );
		// Inyecta el alt de la biblioteca en <img> del contenido que lo tengan vacío (WP 6.0+).
		add_filter( 'wp_content_img_tag', array( __CLASS__, 'content_img_alt' ), 10, 3 );
	}

	/* ------------------------------------------------------------------ rutas */

	public static function routes() {
		$admin = function () {
			return current_user_can( 'manage_options' );
		};
		$id_arg = array( 'id' => array( 'validate_callback' => function ( $v ) { return is_numeric( $v ); } ) );

		register_rest_route( self::NS, '/status', array( 'methods' => 'GET', 'callback' => array( __CLASS__, 'status' ), 'permission_callback' => $admin ) );
		register_rest_route( self::NS, '/posts', array( 'methods' => 'GET', 'callback' => array( __CLASS__, 'list_posts' ), 'permission_callback' => $admin ) );
		register_rest_route( self::NS, '/posts/(?P<id>\d+)/seo', array( 'methods' => 'POST', 'callback' => array( __CLASS__, 'update_post_seo' ), 'permission_callback' => $admin, 'args' => $id_arg ) );
		register_rest_route( self::NS, '/media', array( 'methods' => 'GET', 'callback' => array( __CLASS__, 'list_media' ), 'permission_callback' => $admin ) );
		register_rest_route( self::NS, '/media/(?P<id>\d+)', array( 'methods' => 'POST', 'callback' => array( __CLASS__, 'update_media' ), 'permission_callback' => $admin, 'args' => $id_arg ) );
		register_rest_route( self::NS, '/robots', array(
			array( 'methods' => 'GET', 'callback' => array( __CLASS__, 'get_robots' ), 'permission_callback' => $admin ),
			array( 'methods' => 'POST', 'callback' => array( __CLASS__, 'set_robots' ), 'permission_callback' => $admin ),
		) );
		register_rest_route( self::NS, '/llms', array(
			array( 'methods' => 'GET', 'callback' => array( __CLASS__, 'get_llms' ), 'permission_callback' => $admin ),
			array( 'methods' => 'POST', 'callback' => array( __CLASS__, 'set_llms' ), 'permission_callback' => $admin ),
		) );
	}

	/* ----------------------------------------------------------------- status */

	public static function status() {
		return array(
			'connector_version' => self::VERSION,
			'wp_version'        => get_bloginfo( 'version' ),
			'site_url'          => home_url( '/' ),
			'name'              => get_bloginfo( 'name' ),
			'description'       => get_bloginfo( 'description' ),
			'language'          => get_bloginfo( 'language' ),
			'blog_public'       => (bool) get_option( 'blog_public' ),
			'yoast_version'     => defined( 'WPSEO_VERSION' ) ? WPSEO_VERSION : null,
			'rankmath_version'  => defined( 'RANK_MATH_VERSION' ) ? RANK_MATH_VERSION : null,
			'seo_plugin'        => self::seo_plugin(),
			'physical_robots'   => file_exists( ABSPATH . 'robots.txt' ),
			'physical_llms'     => file_exists( ABSPATH . 'llms.txt' ),
			'permalinks'        => (string) get_option( 'permalink_structure' ),
		);
	}

	/* ------------------------------------------------------------------ posts */

	public static function list_posts( WP_REST_Request $req ) {
		$types = array_values( get_post_types( array( 'public' => true ), 'names' ) );
		$types = array_diff( $types, array( 'attachment' ) );
		$q     = new WP_Query( array(
			'post_type'      => $types,
			'post_status'    => 'publish',
			'posts_per_page' => min( 200, max( 1, (int) $req->get_param( 'per_page' ) ?: 100 ) ),
			'paged'          => max( 1, (int) $req->get_param( 'page' ) ),
			'orderby'        => 'ID',
			'order'          => 'ASC',
			'no_found_rows'  => false,
		) );
		$items = array();
		foreach ( $q->posts as $p ) {
			$items[] = array(
				'id'               => $p->ID,
				'type'             => $p->post_type,
				'url'              => get_permalink( $p ),
				'title'            => get_the_title( $p ),
				'modified'         => $p->post_modified_gmt,
				'seo_title'        => self::get_seo( $p->ID, 'seo_title' ),
				'meta_description' => self::get_seo( $p->ID, 'meta_description' ),
				'focus_keyword'    => self::get_seo( $p->ID, 'focus_keyword' ),
				'noindex'          => self::get_noindex( $p->ID ),
				'special'          => self::special_role( $p->ID ),
			);
		}
		return array( 'items' => $items, 'total' => (int) $q->found_posts, 'pages' => (int) $q->max_num_pages );
	}

	public static function update_post_seo( WP_REST_Request $req ) {
		$id   = (int) $req['id'];
		$post = get_post( $id );
		if ( ! $post ) {
			return new WP_Error( 'gl_seo_not_found', 'Post no encontrado', array( 'status' => 404 ) );
		}
		if ( ! self::seo_plugin() ) {
			return new WP_Error( 'gl_seo_no_seo_plugin', 'No hay Yoast SEO ni Rank Math activo', array( 'status' => 409 ) );
		}
		$body     = (array) $req->get_json_params();
		$previous = array();
		if ( array_key_exists( 'noindex', $body ) ) {
			// "No indexar": también saca la página del sitemap (Yoast y Rank Math).
			$previous['noindex'] = self::get_noindex( $id );
			self::set_noindex( $id, filter_var( $body['noindex'], FILTER_VALIDATE_BOOLEAN ) );
		}
		foreach ( array( 'seo_title', 'meta_description', 'focus_keyword' ) as $key ) {
			if ( ! array_key_exists( $key, $body ) ) {
				continue;
			}
			$previous[ $key ] = self::get_seo( $id, $key, true );
			self::set_seo( $id, $key, sanitize_text_field( (string) $body[ $key ] ) );
		}
		self::refresh_yoast( $id );
		self::refresh_rankmath();
		clean_post_cache( $id );
		return array( 'ok' => true, 'id' => $id, 'previous' => $previous );
	}

	/* -------------------------------------------------- Yoast SEO / Rank Math */

	/** Plugin SEO activo: 'yoast', 'rankmath' o '' (si están los dos, manda Yoast). */
	private static function seo_plugin() {
		if ( defined( 'WPSEO_VERSION' ) ) {
			return 'yoast';
		}
		if ( defined( 'RANK_MATH_VERSION' ) ) {
			return 'rankmath';
		}
		return '';
	}

	private static function meta_key( $field ) {
		$keys = array(
			'yoast'    => array(
				'seo_title'        => '_yoast_wpseo_title',
				'meta_description' => '_yoast_wpseo_metadesc',
				'focus_keyword'    => '_yoast_wpseo_focuskw',
			),
			'rankmath' => array(
				'seo_title'        => 'rank_math_title',
				'meta_description' => 'rank_math_description',
				'focus_keyword'    => 'rank_math_focus_keyword',
			),
		);
		$plugin = self::seo_plugin();
		return $plugin ? $keys[ $plugin ][ $field ] : '';
	}

	/**
	 * Valor SEO de un post. Rank Math guarda varias keywords separadas por comas: la primera es la principal.
	 * Con $raw = true devuelve el valor tal cual (para poder revertir).
	 */
	private static function get_seo( $id, $field, $raw = false ) {
		$key = self::meta_key( $field );
		if ( ! $key ) {
			return '';
		}
		$value = (string) get_post_meta( $id, $key, true );
		if ( ! $raw && 'focus_keyword' === $field && 'rankmath' === self::seo_plugin() ) {
			$value = trim( explode( ',', $value )[0] );
		}
		return $value;
	}

	private static function set_seo( $id, $field, $value ) {
		$key = self::meta_key( $field );
		if ( 'focus_keyword' === $field && 'rankmath' === self::seo_plugin() && '' !== $value
			&& false === strpos( $value, ',' ) ) {
			// Cambiar solo la keyword principal y conservar las secundarias.
			$parts    = array_map( 'trim', explode( ',', (string) get_post_meta( $id, $key, true ) ) );
			$parts[0] = $value;
			$value    = implode( ',', array_filter( array_unique( $parts ) ) );
		}
		if ( '' === $value ) {
			delete_post_meta( $id, $key );
		} else {
			update_post_meta( $id, $key, $value );
		}
	}

	private static function get_noindex( $id ) {
		if ( 'rankmath' === self::seo_plugin() ) {
			$robots = get_post_meta( $id, 'rank_math_robots', true );
			return is_array( $robots ) && in_array( 'noindex', $robots, true );
		}
		return '1' === get_post_meta( $id, '_yoast_wpseo_meta-robots-noindex', true );
	}

	private static function set_noindex( $id, $noindex ) {
		if ( 'rankmath' === self::seo_plugin() ) {
			$robots = get_post_meta( $id, 'rank_math_robots', true );
			$robots = is_array( $robots ) ? $robots : array();
			$robots = array_values( array_diff( $robots, array( 'index', 'noindex' ) ) );
			if ( $noindex ) {
				$robots[] = 'noindex';
				update_post_meta( $id, 'rank_math_robots', $robots );
			} elseif ( $robots ) {
				$robots[] = 'index';
				update_post_meta( $id, 'rank_math_robots', $robots );
			} else {
				delete_post_meta( $id, 'rank_math_robots' );  // vuelve a la configuración general de Rank Math
			}
			return;
		}
		if ( $noindex ) {
			update_post_meta( $id, '_yoast_wpseo_meta-robots-noindex', '1' );
		} else {
			delete_post_meta( $id, '_yoast_wpseo_meta-robots-noindex' );
		}
	}

	/** Páginas técnicas de WooCommerce (carrito, checkout, mi cuenta). */
	private static function special_role( $id ) {
		if ( ! function_exists( 'wc_get_page_id' ) ) {
			return '';
		}
		foreach ( array( 'cart', 'checkout', 'myaccount' ) as $role ) {
			if ( (int) wc_get_page_id( $role ) === (int) $id ) {
				return $role;
			}
		}
		return '';
	}

	/** Reconstruye el indexable de Yoast para que el cambio se vea en el front al instante. */
	/** Rank Math guarda el sitemap en caché: se vacía para que refleje el noindex. */
	private static function refresh_rankmath() {
		if ( 'rankmath' === self::seo_plugin() && class_exists( 'RankMath\\Sitemap\\Cache' )
			&& method_exists( 'RankMath\\Sitemap\\Cache', 'invalidate_storage' ) ) {
			\RankMath\Sitemap\Cache::invalidate_storage();
		}
	}

	private static function refresh_yoast( $id ) {
		if ( ! function_exists( 'YoastSEO' ) ) {
			return;
		}
		try {
			$builder = YoastSEO()->classes->get( '\Yoast\WP\SEO\Builders\Indexable_Builder' );
			$repo    = YoastSEO()->classes->get( '\Yoast\WP\SEO\Repositories\Indexable_Repository' );
			$current = $repo->find_by_id_and_type( $id, 'post', false );
			$builder->build_for_id_and_type( $id, 'post', $current ? $current : false );
		} catch ( \Throwable $e ) {
			error_log( 'GL SEO Connector: no se pudo refrescar Yoast para ' . $id . ': ' . $e->getMessage() );
		}
	}

	/* ------------------------------------------------------------------ media */

	public static function list_media( WP_REST_Request $req ) {
		$args = array(
			'post_type'      => 'attachment',
			'post_status'    => 'inherit',
			'post_mime_type' => 'image',
			'posts_per_page' => min( 100, max( 1, (int) $req->get_param( 'per_page' ) ?: 50 ) ),
			'paged'          => max( 1, (int) $req->get_param( 'page' ) ),
			'orderby'        => 'ID',
			'order'          => 'DESC',
		);
		if ( (int) $req->get_param( 'missing_alt' ) ) {
			$args['meta_query'] = array(
				'relation' => 'OR',
				array( 'key' => '_wp_attachment_image_alt', 'compare' => 'NOT EXISTS' ),
				array( 'key' => '_wp_attachment_image_alt', 'value' => '' ),
			);
		}
		$q     = new WP_Query( $args );
		$items = array();
		foreach ( $q->posts as $a ) {
			$thumb   = wp_get_attachment_image_src( $a->ID, 'medium' );
			$items[] = array(
				'id'           => $a->ID,
				'url'          => wp_get_attachment_url( $a->ID ),
				'thumb_url'    => $thumb ? $thumb[0] : null,
				'alt'          => (string) get_post_meta( $a->ID, '_wp_attachment_image_alt', true ),
				'title'        => $a->post_title,
				'caption'      => $a->post_excerpt,
				'filename'     => wp_basename( (string) get_attached_file( $a->ID ) ),
				'parent_title' => $a->post_parent ? get_the_title( $a->post_parent ) : null,
			);
		}
		return array( 'items' => $items, 'total' => (int) $q->found_posts, 'pages' => (int) $q->max_num_pages );
	}

	public static function update_media( WP_REST_Request $req ) {
		$id = (int) $req['id'];
		if ( 'attachment' !== get_post_type( $id ) ) {
			return new WP_Error( 'gl_seo_not_found', 'Imagen no encontrada', array( 'status' => 404 ) );
		}
		$body     = (array) $req->get_json_params();
		$post     = get_post( $id );
		$previous = array();
		if ( array_key_exists( 'alt', $body ) ) {
			$previous['alt'] = (string) get_post_meta( $id, '_wp_attachment_image_alt', true );
			update_post_meta( $id, '_wp_attachment_image_alt', sanitize_text_field( (string) $body['alt'] ) );
		}
		$update = array( 'ID' => $id );
		if ( array_key_exists( 'title', $body ) ) {
			$previous['title']    = $post->post_title;
			$update['post_title'] = sanitize_text_field( (string) $body['title'] );
		}
		if ( array_key_exists( 'caption', $body ) ) {
			$previous['caption']    = $post->post_excerpt;
			$update['post_excerpt'] = sanitize_textarea_field( (string) $body['caption'] );
		}
		if ( count( $update ) > 1 ) {
			wp_update_post( $update );
		}
		return array( 'ok' => true, 'id' => $id, 'previous' => $previous );
	}

	public static function content_img_alt( $tag, $context, $attachment_id ) {
		if ( ! $attachment_id || preg_match( '/\balt=("|\')[^"\']+\1/i', $tag ) ) {
			return $tag;
		}
		$alt = trim( (string) get_post_meta( $attachment_id, '_wp_attachment_image_alt', true ) );
		if ( '' === $alt ) {
			return $tag;
		}
		$alt = esc_attr( $alt );
		if ( preg_match( '/\balt=("|\')\1/i', $tag ) ) {
			return preg_replace( '/\balt=("|\')\1/i', 'alt="' . $alt . '"', $tag, 1 );
		}
		return preg_replace( '/<img\b/i', '<img alt="' . $alt . '"', $tag, 1 );
	}

	/* ----------------------------------------------------------------- robots */

	public static function get_robots() {
		return array(
			'extra_rules'     => (string) get_option( self::OPT_EXTRA, '' ),
			'ai_policy'       => (string) get_option( self::OPT_AI, 'unmanaged' ),
			'physical_robots' => file_exists( ABSPATH . 'robots.txt' ),
		);
	}

	public static function set_robots( WP_REST_Request $req ) {
		$body     = (array) $req->get_json_params();
		$previous = self::get_robots();
		unset( $previous['physical_robots'] );
		if ( array_key_exists( 'extra_rules', $body ) ) {
			update_option( self::OPT_EXTRA, sanitize_textarea_field( (string) $body['extra_rules'] ), false );
		}
		if ( array_key_exists( 'ai_policy', $body ) ) {
			$policy = (string) $body['ai_policy'];
			if ( ! in_array( $policy, array( 'unmanaged', 'allow_all', 'allow_search', 'block_all' ), true ) ) {
				return new WP_Error( 'gl_seo_bad_policy', 'Política no válida', array( 'status' => 400 ) );
			}
			update_option( self::OPT_AI, $policy, false );
		}
		$out             = array( 'ok' => true, 'previous' => $previous );
		$out['warning']  = file_exists( ABSPATH . 'robots.txt' ) ? 'Existe un robots.txt físico: WordPress no aplicará estas reglas hasta borrarlo.' : null;
		return $out;
	}

	public static function robots_txt( $output, $public ) {
		if ( ! $public ) {
			return $output;
		}
		$policy = get_option( self::OPT_AI, 'unmanaged' );
		$lines  = array();
		if ( 'unmanaged' !== $policy ) {
			$lines[] = '';
			$lines[] = '# Bots de IA (gestionado por GL SEO Connector)';
			foreach ( self::AI_BOTS as $bot => $is_training ) {
				$block   = ( 'block_all' === $policy ) || ( 'allow_search' === $policy && $is_training );
				$lines[] = 'User-agent: ' . $bot;
				$lines[] = $block ? 'Disallow: /' : 'Allow: /';
				$lines[] = '';
			}
		}
		$extra = trim( (string) get_option( self::OPT_EXTRA, '' ) );
		if ( '' !== $extra ) {
			$lines[] = '# Reglas adicionales (GL SEO Connector)';
			$lines[] = $extra;
		}
		return rtrim( $output ) . "\n" . implode( "\n", $lines ) . "\n";
	}

	/* ------------------------------------------------------------------- llms */

	public static function get_llms() {
		return array(
			'content'       => (string) get_option( self::OPT_LLMS, '' ),
			'physical_llms' => file_exists( ABSPATH . 'llms.txt' ),
		);
	}

	public static function set_llms( WP_REST_Request $req ) {
		$body     = (array) $req->get_json_params();
		$previous = array( 'content' => (string) get_option( self::OPT_LLMS, '' ) );
		update_option( self::OPT_LLMS, sanitize_textarea_field( (string) ( $body['content'] ?? '' ) ), false );
		return array( 'ok' => true, 'previous' => $previous );
	}

	public static function serve_llms( $wp ) {
		$path = trim( (string) wp_parse_url( $_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH ), '/' );
		$home = trim( (string) wp_parse_url( home_url(), PHP_URL_PATH ), '/' );
		if ( $path !== ltrim( $home . '/llms.txt', '/' ) ) {
			return;
		}
		$content = (string) get_option( self::OPT_LLMS, '' );
		if ( '' === $content ) {
			return;
		}
		header( 'Content-Type: text/plain; charset=utf-8' );
		header( 'X-Robots-Tag: noindex' );
		echo $content; // phpcs:ignore WordPress.Security.EscapeOutput.OutputNotEscaped -- texto plano.
		exit;
	}
}

GL_SEO_Connector::init();

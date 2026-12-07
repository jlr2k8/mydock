ARG MYDOCK_BASE_IMAGE=joshlrogers/apache
FROM ${MYDOCK_BASE_IMAGE}

ARG PHP_VERSION
ARG JPEG_VERSION='v9c'
ARG PNG_VERSION='1.6.34'

RUN apt update \
    && apt install -y libgd3 libgd-dev sqlite3 libsqlite3-dev libonig-dev libbz2-dev libzip-dev libzip4 pkg-config libpsl-dev

## LibJPEG
RUN    wget http://www.ijg.org/files/jpegsrc.${JPEG_VERSION}.tar.gz --output-document /tmp/jpegsrc.${JPEG_VERSION}.tar.gz \
    && cd /tmp && tar xzf jpegsrc.${JPEG_VERSION}.tar.gz \
    && cd jpeg-9c \
    && ./configure \
    && make clean \
    && make \
    && make install clean \
    && cd \
    && rm -rf /tmp/jpeg-9c

## LibPNG
RUN    wget ftp://ftp-osl.osuosl.org/pub/libpng/src/libpng16/libpng-${PNG_VERSION}.tar.gz --output-document /tmp/libpng-${PNG_VERSION}.tar.gz \
    && cd /tmp && tar xzf libpng-${PNG_VERSION}.tar.gz \
    && cd libpng-${PNG_VERSION} \
    && ./configure \
    && make clean \
    && make \
    && make install clean \
    && cd \
    && rm -rf /tmp/libpng-${PNG_VERSION}

# PHP
RUN echo >> /usr/local/apache2/conf/httpd.conf \
    && echo '# LoadModule php_module /usr/local/apache2/modules/libphp.so' >> /usr/local/apache2/conf/httpd.conf \
    && wget https://www.php.net/distributions/php-${PHP_VERSION}.tar.bz2 --output-document /tmp/php-${PHP_VERSION}.tar.bz2 \
    && tar xjf /tmp/php-${PHP_VERSION}.tar.bz2 --directory /tmp \
    && cd /tmp/php-${PHP_VERSION} \
    && export PKG_CONFIG_PATH="/usr/lib/pkgconfig:/usr/lib64/pkgconfig:${PKG_CONFIG_PATH}" \
    && export OPENSSL_LIBS="-L/usr/lib -L/usr/lib64 -lssl -lcrypto -lz" \
    && export OPENSSL_CFLAGS="-I/usr/include" \
    && export CURL_CFLAGS="-I/usr/include" \
    && export CURL_LIBS="-L/usr/lib -L/usr/lib64 -lcurl -lssl -lcrypto -lz -lpsl" \
    && ./configure \
        --with-zlib \
        --enable-gd \
        --enable-exif \
        --enable-mbstring \
        --with-jpeg-dir \
        --with-png-dir \
        --with-apxs2=/usr/local/apache2/bin/apxs \
        --with-curl \
        --with-openssl=/usr \
        --with-mysqli \
        --with-pdo-mysql \
        --with-bz2 \
        --enable-opcache=yes \
        --enable-bcmath \
        --with-zip \
    && make clean \
    && make \
    && make install clean \
    && rm -rf /tmp/* \
    && echo >> /usr/local/apache2/conf/inc/load_modules.conf \
    && echo 'LoadModule php_module /usr/local/apache2/modules/libphp.so' >> /usr/local/apache2/conf/inc/load_modules.conf

COPY php.ini /usr/local/lib/php.ini

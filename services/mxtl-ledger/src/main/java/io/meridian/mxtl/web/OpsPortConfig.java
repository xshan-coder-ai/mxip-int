package io.meridian.mxtl.web;

import org.apache.catalina.connector.Connector;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * The operations listener (P-015, M25): a second Tomcat connector on {@code mxtl.ops.port} (8081; 0 = off). What it
 * serves is decided by {@link OpsAccess}; NetworkPolicy lets only the operations namespace reach it.
 */
@Configuration(proxyBeanMethods = false)
public class OpsPortConfig {

    @Bean
    WebServerFactoryCustomizer<TomcatServletWebServerFactory> opsConnector(@Value("${mxtl.ops.port:8081}") int port) {
        return factory -> {
            if (port <= 0) return;
            Connector c = new Connector(TomcatServletWebServerFactory.DEFAULT_PROTOCOL);
            c.setPort(port);
            factory.addAdditionalConnectors(c);
        };
    }
}

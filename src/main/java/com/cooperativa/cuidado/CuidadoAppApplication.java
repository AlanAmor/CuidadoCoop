package com.cooperativa.cuidado;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;

@SpringBootApplication(exclude = UserDetailsServiceAutoConfiguration.class)
public class CuidadoAppApplication {

    public static void main(String[] args) {
        SpringApplication.run(CuidadoAppApplication.class, args);
    }
}

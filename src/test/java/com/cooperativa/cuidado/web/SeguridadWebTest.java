package com.cooperativa.cuidado.web;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockHttpSession;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.redirectedUrl;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest(properties = {
        "spring.datasource.url=jdbc:h2:mem:seguridadtest;DB_CLOSE_DELAY=-1",
        "spring.datasource.driver-class-name=org.h2.Driver",
        "spring.datasource.username=sa",
        "spring.datasource.password=",
        "spring.jpa.hibernate.ddl-auto=create-drop",
        "app.seguridad.activa=true",
        "app.cuentas.demo=false",
        "app.datos.demo=false",
        "app.cuentas.admin.password=admin123"
})
@AutoConfigureMockMvc
class SeguridadWebTest {
    @Autowired
    private MockMvc mockMvc;

    @Test
    void rechazaPeticionesSinTokenYRenuevaLaSesionAlIngresar() throws Exception {
        mockMvc.perform(post("/login").param("username", "admin").param("password", "admin123"))
                .andExpect(status().isForbidden());

        MvcResult login = mockMvc.perform(get("/login")).andExpect(status().isOk()).andReturn();
        MockHttpSession session = (MockHttpSession) login.getRequest().getSession(false);
        String oldId = session.getId();
        Matcher token = Pattern.compile("name=\"_csrf\" value=\"([^\"]+)\"")
                .matcher(login.getResponse().getContentAsString());
        assertTrue(token.find());

        mockMvc.perform(post("/login").session(session)
                        .param("_csrf", token.group(1))
                        .param("username", "admin").param("password", "admin123"))
                .andExpect(status().is3xxRedirection())
                .andExpect(redirectedUrl("/"));
        assertNotEquals(oldId, session.getId());

        MvcResult dashboard = mockMvc.perform(get("/").session(session))
                .andExpect(status().isOk()).andReturn();
        Matcher dashboardToken = Pattern.compile("id=\"csrf-token\" name=\"_csrf\" value=\"([^\"]+)\"")
                .matcher(dashboard.getResponse().getContentAsString());
        assertTrue(dashboardToken.find());
        mockMvc.perform(post("/logout").session(session).header("X-CSRF-TOKEN", "invalid"))
                .andExpect(status().isForbidden());
        mockMvc.perform(post("/logout").session(session).header("X-CSRF-TOKEN", dashboardToken.group(1)))
                .andExpect(status().is3xxRedirection())
                .andExpect(redirectedUrl("/login?salio=true"));
    }
}

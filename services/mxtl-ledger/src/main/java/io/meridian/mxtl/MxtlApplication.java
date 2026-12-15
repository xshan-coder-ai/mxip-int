package io.meridian.mxtl;

import io.meridian.mxtl.config.MxtlProperties;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication
@EnableScheduling
@EnableConfigurationProperties({MxtlProperties.class, io.meridian.mxtl.approval.ApprovalProperties.class,
        io.meridian.mxtl.recon.LostWindowProperties.class, io.meridian.mxtl.dr.DrProperties.class,
        io.meridian.mxtl.profile.DecimalProfileProperties.class})
public class MxtlApplication {
    public static void main(String[] args) {
        SpringApplication.run(MxtlApplication.class, args);
    }
}

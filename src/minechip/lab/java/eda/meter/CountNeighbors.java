package eda.meter;
import eda.Meter;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.BlockBehaviour;
import net.minecraft.world.level.redstone.Orientation;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.*;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(BlockBehaviour.BlockStateBase.class)
public abstract class CountNeighbors {
    @Inject(method="handleNeighborChanged",at=@At("HEAD"))
    private void sample(Level w, BlockPos p, Block source, Orientation pose, boolean moving, CallbackInfo ci) {
        Meter.neighbor(w,p,(BlockState)(Object)this);
    }
}
